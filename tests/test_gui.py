"""画面の骨組みのテスト。画面を出さない offscreen で動かす。"""
import os
import re
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from ltl_prep.gui import theme  # noqa: E402


# --- テーマ（Qt を使わない） -------------------------------------------------

DESIGN_MD = Path(__file__).resolve().parents[1] / "docs" / "design.md"


def test_theme_matches_design_table():
    """design.md §8 の表に書いた色がすべて theme.py の定数にある。"""
    text = DESIGN_MD.read_text(encoding="utf-8")
    section = text.split("## 8. 配色", 1)[1].split("\n## ", 1)[0]
    in_doc = {c.upper() for c in re.findall(r"#[0-9A-Fa-f]{6}", section)}
    in_theme = {v.upper() for k, v in vars(theme).items()
                if k.isupper() and isinstance(v, str) and v.startswith("#")}
    assert in_doc and in_doc <= in_theme


@pytest.mark.parametrize("fg,bg", [
    (theme.PRIMARY_TEXT, theme.PRIMARY),
    (theme.PRIMARY_TEXT, theme.PRIMARY_PRESSED),
    (theme.TEXT, theme.BG),
    (theme.TEXT, theme.PANEL),
    (theme.TEXT, theme.SELECTED_ROW),
    (theme.TEXT, theme.NOTE_BG),
    (theme.ERROR, theme.BG),
    (theme.ERROR, theme.PANEL),
])
def test_contrast_meets_aa(fg, bg):
    """本文・ボタン・エラーの文字は 4.5:1 以上（WCAG AA）。"""
    assert theme.contrast_ratio(fg, bg) >= 4.5


def test_secondary_text_contrast():
    """補足文字・ナビの選択は大きめの文字・UI部品の基準 3:1 以上。"""
    assert theme.contrast_ratio(theme.SUBTEXT, theme.BG) >= 3.0
    assert theme.contrast_ratio(theme.NAV_SELECTED_TEXT, theme.NAV_SELECTED) >= 3.0


def test_old_green_failed_contrast():
    """移行元の緑（#4CAF50）は基準に届かなかったことの確認（変更理由の記録）。"""
    assert theme.contrast_ratio("#FFFFFF", "#4CAF50") < 4.5


def test_stylesheet_has_no_external_resources():
    """スタイルシートから外部のフォントや画像を読み込まない。"""
    css = theme.stylesheet()
    assert "url(" not in css and "http" not in css and "@import" not in css


# --- 画面（Qt を使う） --------------------------------------------------------

QtWidgets = pytest.importorskip("PyQt6.QtWidgets")


@pytest.fixture(scope="module")
def app():
    from ltl_prep.gui.app import create_app
    return create_app([])


@pytest.fixture
def win(app):
    from ltl_prep.gui.main_window import MainWindow
    w = MainWindow()
    yield w
    w.runner.wait(5000)
    w.close()
    w.deleteLater()


def test_nav_switches_pages(win):
    for key in ("split", "stamp", "schedule", "rename", "settings"):
        win.show_page(key)
        assert win.current_key() == key


def test_nav_separator_not_selectable(win):
    sep_rows = [i for i, k in enumerate(win._nav_keys) if k is None]
    assert sep_rows
    from PyQt6.QtCore import Qt
    assert win.nav.item(sep_rows[0]).flags() == Qt.ItemFlag.NoItemFlags


def test_forward_hands_output_to_next_step(win, tmp_path):
    """番号付与の出力フォルダを「次へ」で証拠説明書の入力にする。"""
    out = tmp_path / "甲号証_番号付"
    out.mkdir()
    stamp = win.pages["stamp"]
    stamp.show_result("完了", out)
    stamp.next_button.click()
    assert win.current_key() == "schedule"
    assert win.pages["schedule"].folder.path() == os.path.normpath(str(out))


def test_rename_has_no_next(win, tmp_path):
    page = win.pages["rename"]
    page.show_result("完了", tmp_path)
    assert page.next_button.isHidden()


def test_path_picker_rejects_wrong_kind(win, tmp_path):
    from ltl_prep.gui.widgets import PathPicker
    txt = tmp_path / "a.txt"
    txt.write_text("x")
    pdf_picker = PathPicker("file", exts=(".pdf",))
    assert not pdf_picker.set_path(str(txt))
    assert not pdf_picker.set_path(str(tmp_path))          # フォルダは不可
    assert not pdf_picker.set_path(str(tmp_path / "no.pdf"))  # 存在しない
    folder_picker = PathPicker("folder")
    assert not folder_picker.set_path(str(txt))
    assert folder_picker.set_path(str(tmp_path))


def test_error_label_is_plain_text(win):
    """エラー文はHTMLとして解釈しない（ファイル名に < などがあっても崩れない）。"""
    from PyQt6.QtCore import Qt
    page = win.pages["split"]
    page.show_error("<b>x</b>")
    assert page.error.textFormat() == Qt.TextFormat.PlainText


def test_describe_error_hides_unexpected_details():
    from ltl_prep.ai.http import AuthError
    from ltl_prep.gui.worker import describe_error
    assert describe_error(ValueError("入力が不正です")) == "入力が不正です"
    assert describe_error(AuthError("APIキーが無効です")) == "APIキーが無効です"
    msg = describe_error(RuntimeError("secret-key-123"))
    assert "secret-key-123" not in msg and "RuntimeError" in msg


def _wait_idle(app, runner, timeout=5.0):
    import time
    end = time.monotonic() + timeout
    while runner.busy and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    assert not runner.busy


def test_job_success_and_failure(app, win):
    from ltl_prep.gui.worker import Job
    page = win.pages["split"]
    got = []
    assert page.start_job(Job(lambda: 42), got.append)
    _wait_idle(app, win.runner)
    assert got == [42] and page.error.isHidden()

    def boom():
        raise ValueError("区切り位置が範囲外です")
    assert page.start_job(Job(boom), got.append)
    _wait_idle(app, win.runner)
    assert got == [42]
    assert not page.error.isHidden() and "範囲外" in page.error.text()


def test_only_one_job_at_a_time(app, win):
    import threading
    from ltl_prep.gui.worker import Job
    gate = threading.Event()
    a, b = win.pages["split"], win.pages["stamp"]
    assert a.start_job(Job(gate.wait, 5), lambda _: None)
    assert not b.start_job(Job(lambda: 1), lambda _: None)
    assert not b.error.isHidden()
    gate.set()
    _wait_idle(app, win.runner)


def test_job_progress(app, win):
    from ltl_prep.gui.worker import Job

    def work(progress):
        for i in range(3):
            progress(i + 1, 3)
        return "done"
    page = win.pages["split"]
    got = []
    assert page.start_job(Job(work, with_progress=True), got.append)
    _wait_idle(app, win.runner)
    assert got == ["done"]
    assert page.progress.maximum() == 3 and page.progress.value() == 3


def test_startup_makes_no_network_connection(app, monkeypatch):
    """メイン画面を作って全画面を表示しても、ネットワークに接続しない（design.md §5.5）。"""
    import socket
    calls = []

    def deny(self, *a, **k):
        calls.append(a)
        raise AssertionError("起動時に接続しようとしました")
    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket.socket, "connect_ex", deny)
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: deny(None, *a))

    from ltl_prep.gui.main_window import MainWindow
    w = MainWindow()
    w.show()
    for key in ("split", "stamp", "schedule", "rename", "settings"):
        w.show_page(key)
        app.processEvents()
    w.close()
    assert calls == []
