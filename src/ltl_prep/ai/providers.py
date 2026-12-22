"""6つのAIプロバイダ（Anthropic / OpenAI / Google / Bedrock / Ollama / LM Studio）への依頼と返答の読み取り。

どのプロバイダも「PNG画像1枚と指示文を送り、JSONの文字列を受け取る」という同じ形にそろえる。
- 返答の形は、各社の「決まった形で返す」機能（JSON スキーマ）で EXTRACTION_SCHEMA に固定する。
  このPCの中のAI（Ollama・LM Studio）には形を指定しない。llama.cpp の文法による制約は
  語彙の大きいモデル（Gemma は約26万語）で1語ごとの計算が重く、遅くなるため（2026-12-08）。
- それでも返答の中身は core.schedule.validate_extraction で必ず検証し、合わなければ使わない。
- AIには画像と指示文だけを渡す。ツール（関数呼び出し・Web検索・ファイル操作など）は一切渡さない。
"""
from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from urllib.parse import quote

from ltl_prep.ai import endpoints, http
from ltl_prep.ai.bedrock_key import parse_short_term_key
from ltl_prep.core.schedule import (
    EXTRACTION_PROMPT, EXTRACTION_SCHEMA, EXTRACTION_SCHEMA_NAME, OCR_HINT_HEAD, OCR_HINT_MAX, OCR_HINT_TAIL,
    validate_extraction,
)

ANTHROPIC, OPENAI, GOOGLE, BEDROCK, OLLAMA = "anthropic", "openai", "google", "bedrock", "ollama"
LMSTUDIO = "lmstudio"
PROVIDERS = (ANTHROPIC, OPENAI, GOOGLE, BEDROCK, OLLAMA, LMSTUDIO)
LOCAL_PROVIDERS = (OLLAMA, LMSTUDIO)   # このPCの中で動く（APIキーなし・画像はPCの外に出ない）
DISPLAY_NAMES = {
    ANTHROPIC: "Anthropic（Claude）",
    OPENAI: "OpenAI",
    GOOGLE: "Google（Gemini）",
    BEDROCK: "Amazon Bedrock",
    OLLAMA: "Ollama（このPC内）",
    LMSTUDIO: "LM Studio（このPC内）",
}

# 既定モデル（2026-12時点）。アプリの更新で差し替える。
DEFAULT_MODELS = {
    ANTHROPIC: "claude-sonnet-5-5",
    OPENAI: "gpt-6.2-sol",
    GOOGLE: "gemini-3.8-flash",
    BEDROCK: "global.anthropic.claude-sonnet-5-5",
    OLLAMA: "",   # 利用者のPCに入っているモデルから選ぶ
    LMSTUDIO: "",
}

# 思考を伴うモデルでも返答が途中で切れないよう余裕を持たせる（返答自体は短い）
MAX_OUTPUT_TOKENS = 4096
CLOUD_TIMEOUT = 120.0
BEDROCK_TIMEOUT = 180.0   # Bedrock は新しいスキーマの初回に準備の時間がかかる（最大90秒ほど）
LOCAL_TIMEOUT = 600.0

# 手入力のモデル名に許す文字（URL・ヘッダーへの混入を防ぐ）
_MODEL_RE = re.compile(r"^[A-Za-z0-9._:\-]{1,128}$")
# Ollama のモデル名は「名前空間/モデル:タグ」の形もある
_OLLAMA_MODEL_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._\-]*(/[A-Za-z0-9][A-Za-z0-9._\-]*)?(:[A-Za-z0-9._\-]+)?$"
)
# LM Studio のモデル名は「発行元/モデル」の形。量子化の違いを「@q4_k_m」で付けることもある
_LMSTUDIO_MODEL_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._\-]*(/[A-Za-z0-9][A-Za-z0-9._\-]*)?(@[A-Za-z0-9._\-]+)?$"
)
# このPCの中のモデルで許す系統（名前の先頭）。docs/design.md「Ollama の扱い」
OLLAMA_ALLOWED_FAMILIES = ("gemma", "qwen")   # Gemma（Google）と Qwen（Alibaba）。どちらも Apache-2.0 系の公開モデル


def is_local(provider: str) -> bool:
    return provider in LOCAL_PROVIDERS


def is_allowed_local_model(provider: str, model: str) -> bool:
    """Gemma 系・Qwen 系だけ許す。LM Studio は「google/gemma-…」「qwen/qwen4-…」のように発行元が付くので、最後の部分で見る。"""
    name = model.lower()
    if provider == LMSTUDIO:
        name = name.rsplit("/", 1)[-1]
    return name.startswith(OLLAMA_ALLOWED_FAMILIES)


def is_valid_model_name(provider: str, model: str) -> bool:
    if provider == OLLAMA:
        return bool(model) and len(model) <= 128 and bool(_OLLAMA_MODEL_RE.match(model))
    if provider == LMSTUDIO:
        return bool(model) and len(model) <= 128 and bool(_LMSTUDIO_MODEL_RE.match(model))
    return bool(_MODEL_RE.match(model or ""))


# Bedrock の推論プロファイルの頭と、使えるリージョン（2026-12 の AWS の説明による。global は全リージョン）
_BEDROCK_GEO = {
    "us": ("us-", "ca-"),
    "ca": ("ca-",),
    "eu": ("eu-",),
    "apac": ("ap-",),
    "jp": ("ap-northeast-1", "ap-northeast-3"),
    "au": ("ap-southeast-2", "ap-southeast-4"),
}


def bedrock_region_problem(model: str, region: str) -> str:
    """モデル名の頭（us. / eu. / jp. など）がキーのリージョンで使えないとき、その説明を返す。合っていれば空。"""
    geo = model.split(".", 1)[0] if "." in model else ""
    allowed = _BEDROCK_GEO.get(geo)
    if not allowed or region.startswith(allowed):
        return ""
    return (f"キーのリージョン（{region}）では、「{geo}.」で始まるモデル（{model}）は使えません。"
            f"モデル名の頭を「global.」にするか、そのリージョンで発行したキーを使ってください。")


@dataclass(frozen=True)
class Request:
    url: str
    headers: dict
    payload: dict
    timeout: float


# ---- 依頼の組み立て（送り先ごとに1つ） ----------------------------------------

def _user(content) -> list[dict]:
    return [{"role": "user", "content": content}]


def _data_url(img: str) -> str:
    return f"data:image/png;base64,{img}"


def _anthropic_request(model: str, key: str, img: str, prompt: str) -> Request:
    return Request(
        endpoints.ANTHROPIC_URL,
        {"x-api-key": key, "anthropic-version": "2023-06-01"},
        {
            "model": model,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "output_config": {"format": {"type": "json_schema", "schema": EXTRACTION_SCHEMA}},
            "messages": _user([
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": img}},
                {"type": "text", "text": prompt},
            ]),
        },
        CLOUD_TIMEOUT,
    )


def _openai_request(model: str, key: str, img: str, prompt: str) -> Request:
    return Request(
        endpoints.OPENAI_URL,
        {"Authorization": f"Bearer {key}"},
        {
            "model": model,
            "max_output_tokens": MAX_OUTPUT_TOKENS,
            "store": False,
            "text": {"format": {"type": "json_schema", "name": EXTRACTION_SCHEMA_NAME,
                                "schema": EXTRACTION_SCHEMA, "strict": True}},
            "input": _user([
                {"type": "input_image", "image_url": _data_url(img)},
                {"type": "input_text", "text": prompt},
            ]),
        },
        CLOUD_TIMEOUT,
    )


def _google_request(model: str, key: str, img: str, prompt: str) -> Request:
    return Request(
        endpoints.GOOGLE_URL_TMPL.format(model=quote(model, safe="")),
        {"x-goog-api-key": key},
        {
            "contents": [{"role": "user", "parts": [
                {"inline_data": {"mime_type": "image/png", "data": img}},
                {"text": prompt},
            ]}],
            "generationConfig": {"responseMimeType": "application/json",
                                 "responseJsonSchema": EXTRACTION_SCHEMA,
                                 "maxOutputTokens": MAX_OUTPUT_TOKENS},
        },
        CLOUD_TIMEOUT,
    )


def _bedrock_request(model: str, key: str, img: str, prompt: str) -> Request:
    k = parse_short_term_key(key)
    problem = bedrock_region_problem(model, k.region)
    if problem:
        raise ValueError(problem)
    # Bedrock はスキーマを JSON の文字列で渡す
    schema = {"schema": json.dumps(EXTRACTION_SCHEMA, ensure_ascii=False), "name": EXTRACTION_SCHEMA_NAME}
    return Request(
        endpoints.BEDROCK_URL_TMPL.format(region=k.region, model=quote(model, safe="")),
        {"Authorization": f"Bearer {k.token}"},
        {
            "messages": _user([
                {"image": {"format": "png", "source": {"bytes": img}}},
                {"text": prompt},
            ]),
            "inferenceConfig": {"maxTokens": MAX_OUTPUT_TOKENS},
            "outputConfig": {"textFormat": {"type": "json_schema", "structure": {"jsonSchema": schema}}},
        },
        BEDROCK_TIMEOUT,
    )


def _lmstudio_request(model: str, _key: str, img: str, prompt: str) -> Request:
    """OpenAI 互換の chat/completions。LM Studio の既定ではキーは要らない。"""
    return Request(
        endpoints.LMSTUDIO_BASE + "/v1/chat/completions",
        {},
        {
            "model": model,
            "stream": False,
            "temperature": 0,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "messages": _user([
                {"type": "image_url", "image_url": {"url": _data_url(img)}},
                {"type": "text", "text": prompt},
            ]),
        },
        LOCAL_TIMEOUT,
    )


def _ollama_request(model: str, _key: str, img: str, prompt: str) -> Request:
    return Request(
        endpoints.OLLAMA_BASE + "/api/chat",
        {},
        {"model": model, "stream": False, "messages": [{"role": "user", "content": prompt, "images": [img]}]},
        LOCAL_TIMEOUT,
    )


_BUILDERS = {
    ANTHROPIC: _anthropic_request, OPENAI: _openai_request, GOOGLE: _google_request,
    BEDROCK: _bedrock_request, OLLAMA: _ollama_request, LMSTUDIO: _lmstudio_request,
}


def build_request(provider: str, model: str, key: str, png: bytes, prompt: str = EXTRACTION_PROMPT) -> Request:
    if provider not in PROVIDERS:
        raise ValueError(f"未対応のプロバイダです: {provider}")
    if not is_valid_model_name(provider, model):
        raise ValueError("モデル名に使えない文字が含まれています。")
    if is_local(provider) and not is_allowed_local_model(provider, model):
        raise ValueError(f"{DISPLAY_NAMES[provider]} で使えるのは Gemma 系・Qwen 系の画像対応モデルだけです。")
    return _BUILDERS[provider](model, key, base64.b64encode(png).decode("ascii"), prompt)


# ---- 返答から文字列を取り出す（送り先ごとに1つ） ----------------------------------

def _first_text(parts) -> str:
    for p in parts or []:
        if isinstance(p, dict) and isinstance(p.get("text"), str):
            return p["text"]
    raise http.ProviderError("AIサービスの返事に文章が含まれていませんでした。")


def _of_type(parts, kind: str) -> list[dict]:
    return [c for c in parts if c.get("type") == kind]


def _string(value) -> str:
    if not isinstance(value, str):
        raise TypeError
    return value


def _bedrock_text(resp: dict) -> str:
    content = resp["output"]["message"]["content"]
    if resp.get("stopReason") == "max_tokens" and not any(
            isinstance(c, dict) and isinstance(c.get("text"), str) for c in content):
        raise http.ProviderError("AIが考える途中で出力の上限に達し、返答がありませんでした。")
    return _first_text(content)


_EXTRACTORS = {
    ANTHROPIC: lambda r: _first_text(_of_type(r["content"], "text")),
    OPENAI: lambda r: _first_text(_of_type(_of_type(r.get("output", []), "message")[0].get("content", []),
                                           "output_text")),
    GOOGLE: lambda r: _first_text(r["candidates"][0]["content"]["parts"]),
    BEDROCK: _bedrock_text,
    OLLAMA: lambda r: _string(r["message"]["content"]),
    LMSTUDIO: lambda r: _string(r["choices"][0]["message"]["content"]),
}


def extract_text(provider: str, resp: dict) -> str:
    if provider not in PROVIDERS:
        raise ValueError(f"未対応のプロバイダです: {provider}")
    try:
        return _EXTRACTORS[provider](resp)
    except (KeyError, IndexError, TypeError, AttributeError):
        raise http.ProviderError("AIサービスの返事の形式が想定と違いました。") from None


def prompt_with_ocr(ocr_text: str) -> str:
    """指示文に、PC内のOCRで読んだ文字を添える（最大 OCR_HINT_MAX 文字。空なら添えない）。"""
    t = (ocr_text or "").replace("<<<", "").replace(">>>", "").strip()[:OCR_HINT_MAX]
    if not t:
        return EXTRACTION_PROMPT
    return EXTRACTION_PROMPT + OCR_HINT_HEAD + t + OCR_HINT_TAIL


def extract_fields(provider: str, model: str, key: str, png: bytes, send=http.send_json,
                   ocr_text: str = "") -> dict:
    """画像1枚から証拠説明書の項目を取り出す。検証に通らなければ ExtractionError。

    send は通信関数（テストで差し替えるため）。ocr_text は添えるPC内のOCRの文字（呼ぶ側が送り先で決める）。
    """
    req = build_request(provider, model, key, png, prompt_with_ocr(ocr_text))
    resp = send(req.url, req.payload, req.headers, req.timeout)
    return validate_extraction(extract_text(provider, resp))


# ---- Ollama のモデル一覧 -----------------------------------------------------

# 一覧で見るモデルの数の上限。このPCのポートに別のプログラムが居座っていて数千件を返しても、
# 問い合わせを数千回くり返さないように（レビュー M5）
MAX_LOCAL_MODELS = 100

def list_ollama_vision_models(send=http.send_json) -> list[str]:
    """このPCの Ollama に入っているモデルのうち、許可した系統で画像に対応するものだけを返す。"""
    tags = send(endpoints.OLLAMA_BASE + "/api/tags", None, {}, 10.0, method="GET")
    names = []
    models = tags.get("models", []) if isinstance(tags, dict) else []
    for m in models[:MAX_LOCAL_MODELS] if isinstance(models, list) else []:
        name = m.get("name") if isinstance(m, dict) else None
        if not isinstance(name, str) or not is_valid_model_name(OLLAMA, name):
            continue
        if not name.lower().startswith(OLLAMA_ALLOWED_FAMILIES):
            continue
        info = send(endpoints.OLLAMA_BASE + "/api/show", {"model": name}, {}, 10.0)
        caps = info.get("capabilities", []) if isinstance(info, dict) else []
        if isinstance(caps, list) and "vision" in caps:
            names.append(name)
    return sorted(names)


# ---- LM Studio のモデル一覧 --------------------------------------------------

def list_lmstudio_vision_models(send=http.send_json) -> list[str]:
    """このPCの LM Studio に入っているモデルのうち、Gemma 系・Qwen 系で画像に対応するものだけを返す。

    新しい LM Studio は /api/v1/models（capabilities.vision）、古いものは /api/v0/models（type が vlm）。
    """
    try:
        data = send(endpoints.LMSTUDIO_BASE + "/api/v1/models", None, {}, 10.0, method="GET")
        entries = data.get("models", []) if isinstance(data, dict) else []

        def vision(m):
            caps = m.get("capabilities")
            return isinstance(caps, dict) and caps.get("vision") is True

        def key(m):
            return m.get("key")
    except http.ModelNotFoundError:
        data = send(endpoints.LMSTUDIO_BASE + "/api/v0/models", None, {}, 10.0, method="GET")
        entries = data.get("data", []) if isinstance(data, dict) else []

        def vision(m):
            return m.get("type") == "vlm"

        def key(m):
            return m.get("id")
    names = []
    for m in entries[:MAX_LOCAL_MODELS] if isinstance(entries, list) else []:
        if not isinstance(m, dict):
            continue
        name = key(m)
        if not isinstance(name, str) or not is_valid_model_name(LMSTUDIO, name):
            continue
        if is_allowed_local_model(LMSTUDIO, name) and vision(m):
            names.append(name)
    return sorted(set(names))
