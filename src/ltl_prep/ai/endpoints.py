"""許可済みの通信先。アプリが接続してよいのはここに書いた宛先だけ。

http.send は送信の直前に必ず is_allowed_url で確かめ、外れた宛先には接続しない。
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
OPENAI_URL = "https://api.openai.com/v1/responses"
GOOGLE_URL_TMPL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
BEDROCK_URL_TMPL = "https://bedrock-runtime.{region}.amazonaws.com/model/{model}/converse"
OLLAMA_BASE = "http://127.0.0.1:11434"
LMSTUDIO_BASE = "http://127.0.0.1:1234"   # LM Studio のローカルサーバー（既定のポート）

_FIXED_HTTPS_HOSTS = {
    "api.anthropic.com",
    "api.openai.com",
    "generativelanguage.googleapis.com",
}
_REGION_RE = re.compile(r"^[a-z]{2}(-gov)?-[a-z]+-\d{1,2}$")
_BEDROCK_HOST_RE = re.compile(r"^bedrock-runtime\.([a-z0-9-]+)\.amazonaws\.com$")
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost"}
OLLAMA_PORT = 11434
LMSTUDIO_PORT = 1234
_LOOPBACK_PORTS = {OLLAMA_PORT, LMSTUDIO_PORT}


def is_valid_region(region: str) -> bool:
    return bool(_REGION_RE.match(region or ""))


def is_allowed_url(url: str) -> bool:
    """宛先が許可済みか。外部は HTTPS の決まったホストだけ、Ollama・LM Studio は自PCの決まったポートだけ。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.username or parts.password:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme == "https":
        if parts.port not in (None, 443):
            return False
        if host in _FIXED_HTTPS_HOSTS:
            return True
        m = _BEDROCK_HOST_RE.match(host)
        return bool(m and is_valid_region(m.group(1)))
    if parts.scheme == "http":
        return host in _LOOPBACK_HOSTS and parts.port in _LOOPBACK_PORTS
    return False
