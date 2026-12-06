"""HTTPS 送信（標準ライブラリだけで行う）。

- 宛先は endpoints.is_allowed_url を通ったものだけ。
- 証明書の検証は常に有効（Windows では OS の証明書ストアを使う）。無効にする設定は作らない。
- リダイレクトには従わない（許可外の宛先へ連れていかれないように）。
- 返答の大きさに上限を設ける。
- 例外メッセージに APIキーを含めない。
"""
from __future__ import annotations

import http.client
import json
import ssl
import urllib.error
import urllib.request

from ltl_prep.ai import endpoints

MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class ProviderError(Exception):
    """通信・返答の失敗。メッセージは利用者に見せてよい文言。"""


class AuthError(ProviderError):
    """APIキーが無効・期限切れ・権限なし。以降も必ず失敗するので処理全体を止める。"""


class ModelNotFoundError(ProviderError):
    """モデル名が見つからない（廃止・打ち間違い）。"""


class RateLimitError(ProviderError):
    """呼び出し回数や利用枠の上限。"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ProviderError("通信先から別の宛先へ転送されたため中止しました。")


def _opener():
    ctx = ssl.create_default_context()
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), _NoRedirect())


def _status_error(status: int) -> ProviderError:
    if status in (401, 403):
        return AuthError("APIキーが無効か、期限切れか、このモデルを使う権限がありません。")
    if status == 404:
        return ModelNotFoundError("モデルが見つかりません。設定画面でモデル名を確認してください。")
    if status == 429:
        return RateLimitError("利用回数の上限に達しました。しばらく待ってからやり直してください。")
    if 500 <= status < 600:
        return ProviderError(f"AIサービス側でエラーが起きました（HTTP {status}）。")
    return ProviderError(f"AIサービスへの依頼が受け付けられませんでした（HTTP {status}）。")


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
        with _opener().open(req, timeout=timeout) as resp:
            body = resp.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise _status_error(e.code) from None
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
