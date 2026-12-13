"""HTTPS 送信（標準ライブラリだけで行う）。

- 宛先は endpoints.is_allowed_url を通ったものだけ。
- 証明書の検証は常に有効（Windows では OS の証明書ストアを使う）。無効にする設定は作らない。
- リダイレクトには従わない（許可外の宛先へ連れていかれないように）。
- このPCの中のAI（Ollama・LM Studio）あては、PCのプロキシ設定（環境変数・Windows の設定）を使わず
  直接つなぐ。プロキシを通すと、証拠の画像やOCRの文字が暗号化されないままプロキシへ送られるため
  （2026-12-13 のセキュリティ確認）。クラウドのAIあては、これまでどおりPCのプロキシ設定に従う
  （会社のネットワークなどでプロキシを通らないと外に出られないことがあるため。中身は TLS で守られる）。
- 返答の大きさに上限を設ける。
- 例外メッセージに APIキーを含めない。
"""
from __future__ import annotations

import http.client
import json
import re
import ssl
import time
import urllib.error
import urllib.request

from ltl_prep.ai import endpoints

MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class ProviderError(Exception):
    """通信・返答の失敗。メッセージは利用者に見せてよい文言。

    detail はAIサービスが返した理由の文（短く切り、キーらしきものは伏せたもの）。なければ空。
    """
    detail: str = ""


class AuthError(ProviderError):
    """APIキーが無効・期限切れ・権限なし。以降も必ず失敗するので処理全体を止める。"""


class ModelNotFoundError(ProviderError):
    """モデル名が見つからない（廃止・打ち間違い）。"""


class RateLimitError(ProviderError):
    """呼び出し回数や利用枠の上限。"""


class ServiceError(ProviderError):
    """AIサービスが依頼を断った・サービス側で失敗した（HTTP の 400 や 500 など）。

    status は HTTP の番号。メッセージにはサービスが返した理由（短く切ったもの）を含める。
    """

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


class BadRequestError(ServiceError):
    """依頼の中身が受け付けられなかった（HTTP 400 / 422）。"""


# 理由の文に万一キーらしきものが入っていても見せない
_SECRET_RE = re.compile(r"(bedrock-api-key-|ABSK|sk-|AIza)[A-Za-z0-9+/=_\-]{8,}")
_DETAIL_MAX = 200


def _service_detail(body: bytes) -> str:
    """エラーの返事から、サービスが書いた理由の文を取り出す（なければ空）。"""
    try:
        obj = json.loads(body.decode("utf-8", errors="replace"))
    except (json.JSONDecodeError, ValueError):
        return ""
    msg = ""
    if isinstance(obj, dict):
        err = obj.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or ""
        elif isinstance(err, str):
            msg = err
        msg = msg or obj.get("message") or obj.get("Message") or ""
    elif isinstance(obj, list) and obj and isinstance(obj[0], dict):   # Google は配列で返すことがある
        err = obj[0].get("error")
        msg = err.get("message", "") if isinstance(err, dict) else ""
    if not isinstance(msg, str):
        return ""
    msg = _SECRET_RE.sub("（伏せました）", " ".join(msg.split()))
    msg = "".join(c for c in msg if c.isprintable())
    return msg[:_DETAIL_MAX] + ("…" if len(msg) > _DETAIL_MAX else "")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ProviderError("通信先から別の宛先へ転送されたため中止しました。")


def _opener(direct: bool = False):
    """通信に使う opener。direct なら、PCのプロキシ設定を一切使わない（このPCの中のAIあて）。"""
    ctx = ssl.create_default_context()
    handlers = [urllib.request.HTTPSHandler(context=ctx), _NoRedirect()]
    if direct:
        # 空の ProxyHandler を渡すと、build_opener は既定の（PCの設定を読む）ProxyHandler を入れない
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _status_error(status: int, detail: str = "") -> ProviderError:
    err = _status_error_bare(status, detail)
    err.detail = detail
    return err


def _status_error_bare(status: int, detail: str) -> ProviderError:
    if status in (401, 403):
        return AuthError("APIキーが無効か、期限切れか、このモデルを使う権限がありません。")
    if status == 404:
        return ModelNotFoundError("モデルが見つかりません。設定画面でモデル名を確認してください。")
    if status == 429:
        return RateLimitError("利用回数の上限に達しました。しばらく待ってからやり直してください。")
    why = f"：{detail}" if detail else ""
    if 500 <= status < 600:
        return ServiceError(f"AIサービス側でエラーが起きました（HTTP {status}{why}）。", status)
    if status in (400, 422):
        return BadRequestError(f"AIサービスが依頼を受け付けませんでした（HTTP {status}{why}）。", status)
    return ServiceError(f"AIサービスへの依頼が受け付けられませんでした（HTTP {status}{why}）。", status)


def _read_until(resp, deadline: float) -> bytes:
    """返事を読む。timeout は1回の受信ごとの待ち時間なので、少しずつ返して待たせ続ける相手に備えて
    全体の締め切りも設ける（レビュー M5）。"""
    chunks: list[bytes] = []
    total = 0
    while True:
        if time.monotonic() > deadline:
            raise TimeoutError
        chunk = resp.read(64 * 1024)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            return b"".join(chunks)


def send_json(url: str, payload: dict | None, headers: dict, timeout: float, method: str = "POST") -> dict:
    """JSON を送って JSON を受け取る。宛先が許可外なら送らずに ProviderError。"""
    if not endpoints.is_allowed_url(url):
        raise ProviderError("許可されていない宛先には接続しません。")
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        deadline = time.monotonic() + timeout
        with _opener(direct=endpoints.is_loopback_url(url)).open(req, timeout=timeout) as resp:
            body = _read_until(resp, deadline)
    except urllib.error.HTTPError as e:
        try:
            detail = _service_detail(e.read(16 * 1024))
        except (OSError, http.client.HTTPException):
            detail = ""
        raise _status_error(e.code, detail) from None
    except urllib.error.URLError as e:
        raise ProviderError(f"AIサービスに接続できませんでした（{type(e.reason).__name__}）。") from None
    except TimeoutError:
        raise ProviderError("AIサービスからの返事が時間内にありませんでした。") from None
    except (OSError, http.client.HTTPException) as e:
        # 受信途中の切断など
        raise ProviderError(f"AIサービスとの通信が途中で切れました（{type(e).__name__}）。") from None
    if len(body) > MAX_RESPONSE_BYTES:
        raise ProviderError("AIサービスからの返事が大きすぎます。")
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ProviderError("AIサービスからの返事を読み取れませんでした。") from None
