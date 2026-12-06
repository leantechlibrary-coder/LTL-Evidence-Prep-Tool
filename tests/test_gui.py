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


# --- PDF分割の画面 ---------------------------------------------------------------

def _wait_thumbs(app, grid, timeout=5.0):
    import time
    end = time.monotonic() + timeout
    while grid.is_loading() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


def test_describe_ranges():
    from ltl_prep.gui.pages.split import MAX_RANGES_SHOWN, describe_ranges
    assert describe_ranges([(0, 1), (2, 2), (3, 9)]) == "3個のファイルに分けます：1〜2 / 3 / 4〜10（ページ）"
    many = [(i, i) for i in range(MAX_RANGES_SHOWN + 3)]
    assert describe_ranges(many).endswith("…ほか3件（ページ）")


def test_split_page_end_to_end(app, win, tmp_path):
    from conftest import make_pdf
    src = tmp_path / "束.pdf"
    make_pdf(src, pages=5, text="頁")
    before = src.read_bytes()
    page = win.pages["split"]
    assert not page.run_button.isEnabled()

    assert page.source.set_path(str(src))
    _wait_thumbs(app, page.grid)
    assert page.grid.page_count() == 5
    from PyQt6.QtCore import Qt
    assert all(page.grid.item(i).data(Qt.ItemDataRole.DecorationRole) is not None for i in range(5))
    assert not page.run_button.isEnabled()          # 区切りがないうちは押せない

    page.grid.toggle(0)                              # 1ページ目は区切れない
    assert page.grid.marks == set()
    page.grid.toggle(2)
    page.grid.toggle(4)
    page.grid.toggle(4)                              # 2回で解除
    assert page.grid.marks == {2}
    assert page.grid.file_number(1) == 1 and page.grid.file_number(3) == 2
    assert "2個のファイル" in page.summary.text()
    assert page.run_button.isEnabled()

    page.run_button.click()
    _wait_idle(app, win.runner)
    assert page.error.isHidden(), page.error.text()
    out = page.last_output()
    files = sorted(p.name for p in __import__("pathlib").Path(out).iterdir())
    assert files == ["束_001.pdf", "束_002.pdf"]
    assert src.read_bytes() == before                # 元のPDFは変わらない

    page.next_button.click()
    assert win.current_key() == "stamp"
    assert win.pages["stamp"].folder.path() == os.path.normpath(out)


def test_split_page_rejects_unreadable_pdf(app, win, tmp_path):
    bad = tmp_path / "壊れ.pdf"
    bad.write_bytes(b"not a pdf")
    page = win.pages["split"]
    page.source.set_path(str(bad))
    assert not page.error.isHidden() and "読み込めません" in page.error.text()
    assert page.grid.page_count() == 0 and not page.run_button.isEnabled()


def test_split_page_reload_resets_marks(app, win, tmp_path):
    from conftest import make_pdf
    a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
    make_pdf(a, pages=4)
    make_pdf(b, pages=2)
    page = win.pages["split"]
    page.source.set_path(str(a))
    page.grid.toggle(3)
    page.source.set_path(str(b))                     # 描画の途中で選び直しても止まる
    _wait_thumbs(app, page.grid)
    assert page.grid.page_count() == 2 and page.grid.marks == set()


def test_split_page_keyboard_toggle(app, win, tmp_path):
    from conftest import make_pdf
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    src = tmp_path / "k.pdf"
    make_pdf(src, pages=3)
    page = win.pages["split"]
    page.source.set_path(str(src))
    _wait_thumbs(app, page.grid)
    page.grid.setCurrentRow(1)
    QTest.keyClick(page.grid, Qt.Key.Key_Space)
    assert page.grid.marks == {1}


# --- 証拠番号付与の画面 -------------------------------------------------------------

def _stamp_folder(tmp_path, n=4):
    from conftest import make_pdf
    d = tmp_path / "束_分割"
    d.mkdir()
    for i in range(1, n + 1):
        make_pdf(d / f"束_{i:03d}.pdf", text=f"doc{i}")
    return d


def _labels(page):
    from ltl_prep.gui.pages.stamp import ROLE_LABEL, ROLE_PATH
    from pathlib import Path
    return [(page.list.item(i).data(ROLE_LABEL), Path(page.list.item(i).data(ROLE_PATH)).name)
            for i in range(page.list.count())]


def _select(page, *rows):
    page.list.clearSelection()
    for r in rows:
        page.list.item(r).setSelected(True)


def test_stamp_page_loads_and_numbers(win, tmp_path):
    d = _stamp_folder(tmp_path)
    page = win.pages["stamp"]
    page.accept_input(str(d))
    assert _labels(page) == [("甲001", "束_001.pdf"), ("甲002", "束_002.pdf"),
                             ("甲003", "束_003.pdf"), ("甲004", "束_004.pdf")]
    assert page.run_button.isEnabled()

    _select(page, 1, 2)
    page._set_branch(True)
    assert [lb for lb, _ in _labels(page)] == ["甲001-1", "甲001-2", "甲001-3", "甲002"]

    page.kind_otsu.setChecked(True)
    page.start_number.setValue(5)
    page.style_combo.setCurrentIndex(1)
    assert [lb for lb, _ in _labels(page)] == ["乙第5号証の1", "乙第5号証の2", "乙第5号証の3", "乙第6号証"]


def test_stamp_page_move_and_first_row_unbranched(win, tmp_path):
    d = _stamp_folder(tmp_path, 3)
    page = win.pages["stamp"]
    page.accept_input(str(d))
    _select(page, 1)
    page._set_branch(True)                      # 束_002 が枝番
    _select(page, 1)
    page._move(-1)                              # 先頭へ → 枝番は外れる
    assert _labels(page)[0] == ("甲001", "束_002.pdf")
    _select(page, 0)
    page._move(1)
    page._move(1)
    assert [n for _, n in _labels(page)] == ["束_001.pdf", "束_003.pdf", "束_002.pdf"]
    _select(page, 0)
    page._set_branch(True)                      # 先頭は枝番にできない
    assert _labels(page)[0][0] == "甲001"


def test_stamp_page_bad_custom_prefix_blocks_run(win, tmp_path):
    d = _stamp_folder(tmp_path, 2)
    page = win.pages["stamp"]
    page.accept_input(str(d))
    page.kind_other.setChecked(True)
    page.other_prefix.setText("甲/")
    assert not page.run_button.isEnabled()
    assert not page.summary_error.isHidden()
    page.other_prefix.setText("疎甲")
    assert page.run_button.isEnabled()
    assert _labels(page)[0][0] == "疎甲001"


def test_stamp_page_rotate_one_at_a_time(win, tmp_path):
    from ltl_prep.gui.pages.stamp import ROLE_ROTATE
    d = _stamp_folder(tmp_path, 2)
    page = win.pages["stamp"]
    page.accept_input(str(d))
    _select(page, 0, 1)
    page._rotate()
    assert not page.error.isHidden()
    assert page.list.item(0).data(ROLE_ROTATE) == 0
    _select(page, 1)
    for _ in range(5):
        page._rotate()
    assert page.list.item(1).data(ROLE_ROTATE) == 90


def test_stamp_page_remove_does_not_delete_files(win, tmp_path):
    d = _stamp_folder(tmp_path, 3)
    page = win.pages["stamp"]
    page.accept_input(str(d))
    _select(page, 0)
    page._remove()
    assert [n for _, n in _labels(page)] == ["束_002.pdf", "束_003.pdf"]
    assert (d / "束_001.pdf").exists()


def test_stamp_page_end_to_end(app, win, tmp_path):
    import pymupdf
    d = _stamp_folder(tmp_path, 3)
    before = {p.name: p.read_bytes() for p in d.iterdir()}
    page = win.pages["stamp"]
    page.accept_input(str(d))
    _select(page, 1)
    page._set_branch(True)
    _select(page, 2)
    page._rotate()
    page.run_button.click()
    _wait_idle(app, win.runner)
    assert page.error.isHidden(), page.error.text()
    out = __import__("pathlib").Path(page.last_output())
    assert out.name == "束_分割_番号付"
    assert sorted(p.name for p in out.iterdir()) == ["甲001-1.pdf", "甲001-2.pdf", "甲002.pdf"]
    with pymupdf.open(str(out / "甲002.pdf")) as doc:
        assert doc[0].rotation == 90
        assert "甲002" in doc[0].get_text()
    assert {p.name: p.read_bytes() for p in d.iterdir()} == before

    page.next_button.click()
    assert win.current_key() == "schedule"
    assert win.pages["schedule"].folder.path() == str(out)


def test_stamp_page_reports_failed_file(app, win, tmp_path):
    d = _stamp_folder(tmp_path, 2)
    (d / "束_003.pdf").write_bytes(b"broken")
    page = win.pages["stamp"]
    page.accept_input(str(d))
    page.run_button.click()
    _wait_idle(app, win.runner)
    assert "2件に番号を付けました" in page.result_label.text()
    assert not page.error.isHidden() and "束_003.pdf" in page.error.text()


def test_stamp_preview_renders(app, tmp_path):
    from ltl_prep.gui.pages.stamp import PREVIEW_WIDTH, render_preview
    from conftest import make_pdf
    src = tmp_path / "a.pdf"
    make_pdf(src)
    pm = render_preview(str(src), 0, "甲001", 16, "赤")
    assert pm.width() == PREVIEW_WIDTH and pm.height() > pm.width()
    pm90 = render_preview(str(src), 90, "甲001", 16, "赤")
    assert pm90.width() == PREVIEW_WIDTH and pm90.height() < pm90.width()
