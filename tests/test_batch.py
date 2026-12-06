"""AIでの一括読み取り（通信は偽物に差し替える）。"""
import json

import pytest

from ltl_prep.ai import batch, http
from ltl_prep.ai.providers import ANTHROPIC, BEDROCK


def _reply(title="請求書", date="2024年3月15日"):
    body = {"title": title, "author": "株式会社A", "date": date, "purpose": "請求の事実"}
    return {"content": [{"type": "text", "text": json.dumps(body, ensure_ascii=False)}]}


def _render(path):
    if path.endswith("broken.pdf"):
        raise ValueError("broken")
    return b"\x89PNG fake"


def test_reads_all_and_converts_date():
    sent = []

    def send(url, payload, headers, timeout, method="POST"):
        sent.append(url)
        return _reply()
    seen = []
    res = batch.read_fields(["a.pdf", "b.pdf"], ANTHROPIC, "claude-sonnet-5-5", "k",
                            progress=lambda d, t: seen.append((d, t)), send=send, render=_render)
    assert not res.stopped and not res.cancelled
    assert [r.fields["date"] for r in res.items] == ["R6.3.15", "R6.3.15"]
    assert seen[0] == (0, 2) and seen[-1] == (2, 2)
    assert sent == ["https://api.anthropic.com/v1/messages"] * 2


def test_per_item_failures_continue():
    calls = iter([{"content": [{"type": "text", "text": "not json"}]},
                  http.ProviderError("一時的"),
                  _reply()])

    def send(*a, **k):
        v = next(calls)
        if isinstance(v, Exception):
            raise v
        return v
    res = batch.read_fields(["a.pdf", "broken.pdf", "b.pdf", "c.pdf"], ANTHROPIC, "m", "k",
                            send=send, render=_render)
    assert [r.error for r in res.items] == [
        "読み取り失敗（AIの返答が形式外）",
        "読み取り失敗（PDFを開けません）",
        "読み取り失敗（通信エラー）",
        "",
    ]
    assert res.items[3].fields["title"] == "請求書"


@pytest.mark.parametrize("exc, word", [
    (http.AuthError("x"), "APIキーが無効"),
    (http.ModelNotFoundError("x"), "モデルが見つかりません"),
    (http.RateLimitError("x"), "上限"),
])
def test_fatal_errors_stop(exc, word):
    n = []

    def send(*a, **k):
        n.append(1)
        raise exc
    res = batch.read_fields(["a.pdf", "b.pdf", "c.pdf"], ANTHROPIC, "m", "secret-key", send=send, render=_render)
    assert word in res.stopped and "secret-key" not in res.stopped
    assert len(n) == 1 and res.items == []


def test_bedrock_bad_key_stops_without_sending():
    def send(*a, **k):
        raise AssertionError("送信してはいけない")
    res = batch.read_fields(["a.pdf"], BEDROCK, "global.anthropic.claude-sonnet-5-5", "ABSKlongterm",
                            send=send, render=_render)
    assert "長期キー" in res.stopped


def test_bad_model_name_stops():
    def send(*a, **k):
        raise AssertionError("送信してはいけない")
    res = batch.read_fields(["a.pdf"], ANTHROPIC, "bad model/..", "k", send=send, render=_render)
    assert "モデル名" in res.stopped


def test_cancel_between_items():
    flags = iter([False, True])
    res = batch.read_fields(["a.pdf", "b.pdf"], ANTHROPIC, "m", "k",
                            should_stop=lambda: next(flags), send=lambda *a, **k: _reply(), render=_render)
    assert res.cancelled and len(res.items) == 1
