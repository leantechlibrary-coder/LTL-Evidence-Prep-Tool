"""複数のPDFをAIで順に読み取る。

1件ずつ「1ページ目を画像にする → 送る → 返答を検証する」を行う。
  - 1件だけの失敗（PDFが読めない・返答が形式外・通信の一時的な失敗）は、その行を失敗として次へ進む。
  - 全件に関わる失敗（キーが無効・期限切れ、モデルがない、回数上限）は、そこで止める。
    続けても同じ失敗を繰り返して料金や時間を無駄にするだけなので。
中止の指示があれば、送信中の1件を終えたところでやめる。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ltl_prep.ai import http, providers
from ltl_prep.ai.bedrock_key import BedrockKeyError, parse_short_term_key
from ltl_prep.core.schedule import ExtractionError, render_first_page_png, to_wareki


@dataclass
class ItemResult:
    path: str
    fields: dict | None = None     # 成功時：title / author / date（和暦にしたもの）/ purpose
    error: str = ""                # 失敗時：備考に書く理由（短く）
    detail: str = ""               # 失敗時：画面に出す詳しい理由（AIサービスが返した文など）


@dataclass
class BatchResult:
    items: list[ItemResult] = field(default_factory=list)
    stopped: str = ""              # 全体を止めた理由（止めていなければ空）
    cancelled: bool = False


def _fatal_message(exc: Exception, provider: str) -> str | None:
    """全体を止めるべき失敗なら、利用者向けの文面を返す。"""
    name = providers.DISPLAY_NAMES.get(provider, provider)
    if isinstance(exc, BedrockKeyError):
        return str(exc)
    msg = _fatal_base(exc, provider, name)
    detail = getattr(exc, "detail", "")
    if msg and detail:
        msg += f"（{name} の説明：{detail}）"
    return msg


def bedrock_region_hint(key: str) -> str:
    """Bedrock で断られたときの一言。キーを発行したリージョンでモデルが使えないことが多い。"""
    try:
        region = parse_short_term_key(key).region
    except BedrockKeyError:
        return ""
    return (f"キーのリージョン（{region}）でこのモデルが使えない可能性があります。"
            "AWSコンソールでモデルを有効にしたリージョンに切り替えて、短期キーを発行し直してください。")


def _fatal_base(exc: Exception, provider: str, name: str) -> str | None:
    if isinstance(exc, http.AuthError):
        if provider == providers.LMSTUDIO:
            return ("LM Studio が認証を求めています。このアプリはキーを送らないので、"
                    "LM Studio の Server Settings で「Require Authentication」をオフにしてください。")
        return f"{name} のAPIキーが無効か、このモデルを使う権限がありません。設定画面でキーとモデルを確かめてください。"
    if isinstance(exc, http.ModelNotFoundError):
        return f"{name} で指定したモデルが見つかりません。設定画面でモデル名を変えてください。"
    if isinstance(exc, http.RateLimitError):
        return f"{name} の利用回数の上限に達しました。しばらく待ってから、残りの行を読み取ってください。"
    return None


def read_fields(paths: list[str], provider: str, model: str, key: str,
                progress=None, should_stop=lambda: False,
                send=http.send_json, render=render_first_page_png) -> BatchResult:
    """paths の各PDFの1ページ目をAIで読み、4項目を返す。

    progress(済み件数, 全件数) を1件ごとに呼ぶ。send / render はテストで差し替えるため。
    """
    out = BatchResult()
    total = len(paths)
    for i, path in enumerate(paths):
        if should_stop():
            out.cancelled = True
            break
        if progress is not None:
            progress(i, total)
        try:
            png = render(path)
        except Exception:  # noqa: BLE001 — 壊れたPDF・パスワード付きなど
            out.items.append(ItemResult(path, error="読み取り失敗（PDFを開けません）"))
            continue
        try:
            fields = providers.extract_fields(provider, model, key, png, send=send)
        except ExtractionError:
            out.items.append(ItemResult(path, error="読み取り失敗（AIの返答が形式外）"))
            continue
        except Exception as exc:  # noqa: BLE001
            fatal = _fatal_message(exc, provider)
            # Bedrock で断られたら、まずリージョンのずれを疑う（12-08 の試用で実際にあった）
            region_hint = ""
            if provider == providers.BEDROCK and isinstance(
                    exc, (http.AuthError, http.ModelNotFoundError, http.BadRequestError)):
                region_hint = bedrock_region_hint(key)
            if fatal and region_hint:
                fatal += "\n" + region_hint
            if fatal:
                out.stopped = fatal
                break
            if isinstance(exc, http.ProviderError):
                kind = "AIサービスのエラー" if isinstance(exc, http.ServiceError) else "通信エラー"
                detail = str(exc) + (" " + region_hint if region_hint else "")
                out.items.append(ItemResult(path, error=f"読み取り失敗（{kind}）", detail=detail))
                continue
            if isinstance(exc, ValueError):   # モデル名の形式など、設定の誤り
                out.stopped = str(exc)
                break
            out.items.append(ItemResult(path, error="読み取り失敗"))
            continue
        fields = dict(fields)
        fields["date"] = to_wareki(fields.get("date", ""))
        out.items.append(ItemResult(path, fields=fields))
    if progress is not None:
        progress(len(out.items), total)
    return out
