"""Bedrock 短期APIキーの読み取り。

短期キーは「bedrock-api-key-」＋（署名済みURLを base64 にしたもの）という形。
URL の X-Amz-Credential にリージョン、X-Amz-Date と X-Amz-Expires に有効期限が入っている。
長期キーは「ABSK」で始まる別の形式で、このアプリでは受け付けない（docs/design.md）。

キーの中身は検証のために読むだけで、どこにも保存しない。
"""
from __future__ import annotations

import base64
import binascii
import datetime as _dt
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, urlsplit

from ltl_prep.ai import endpoints

SHORT_PREFIX = "bedrock-api-key-"
LONG_PREFIX = "ABSK"


class BedrockKeyError(ValueError):
    """キーが短期キーとして使えない。メッセージは利用者に見せてよい文言。"""


@dataclass(frozen=True)
class ShortTermKey:
    token: str
    region: str
    expires_at: _dt.datetime   # UTC

    def remaining(self, now: _dt.datetime | None = None) -> _dt.timedelta:
        now = now or _dt.datetime.now(_dt.timezone.utc)
        return self.expires_at - now

    def is_expired(self, now: _dt.datetime | None = None) -> bool:
        return self.remaining(now).total_seconds() <= 0


def parse_short_term_key(key: str, now: _dt.datetime | None = None) -> ShortTermKey:
    """短期キーを読み、リージョンと有効期限を取り出す。使えなければ BedrockKeyError。"""
    token = (key or "").strip()
    if token.startswith(LONG_PREFIX):
        raise BedrockKeyError("長期キーは使えません。AWSコンソールで短期キーを発行して貼り付けてください。")
    if not token.startswith(SHORT_PREFIX):
        raise BedrockKeyError("Bedrock の短期キーではありません（「bedrock-api-key-」で始まるキーを貼り付けてください）。")
    if any(c.isspace() for c in token) or len(token) > 8192:
        raise BedrockKeyError("キーの形式が正しくありません。")
    b64 = token[len(SHORT_PREFIX):]
    try:
        decoded = base64.b64decode(b64 + "=" * (-len(b64) % 4), validate=True).decode("ascii")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise BedrockKeyError("キーの形式が正しくありません。") from None
    url = decoded if "://" in decoded else "https://" + decoded
    try:
        q = parse_qs(urlsplit(url).query)
        cred = unquote(q["X-Amz-Credential"][0]).split("/")
        region = cred[2]
        signed_at = _dt.datetime.strptime(q["X-Amz-Date"][0], "%Y%m%dT%H%M%SZ").replace(tzinfo=_dt.timezone.utc)
        expires_in = int(q["X-Amz-Expires"][0])
    except (KeyError, IndexError, ValueError):
        raise BedrockKeyError("キーの形式が正しくありません。") from None
    if not endpoints.is_valid_region(region):
        raise BedrockKeyError("キーからリージョンを読み取れませんでした。")
    k = ShortTermKey(token=token, region=region, expires_at=signed_at + _dt.timedelta(seconds=expires_in))
    if k.is_expired(now):
        raise BedrockKeyError("このキーは有効期限が切れています。AWSコンソールで新しい短期キーを発行してください。")
    return k
