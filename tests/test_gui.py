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


@pytest.fixture(autouse=True)
def _no_modal_dialogs(monkeypatch):
    """画面のないテストで確認ダイアログが出ると止まってしまうので、出たら記録して「はい」と答える。"""
    try:
        from PyQt6.QtWidgets import QMessageBox
    except ImportError:
        yield []
        return
    asked = []

    def question(_parent, _title, text, *a, **k):
        asked.append(text)
        return QMessageBox.StandardButton.Yes
    monkeypatch.setattr(QMessageBox, "question", staticmethod(question))
    yield asked


@pytest.fixture(scope="module")
def app():
    from ltl_prep.gui.app import create_app
    return create_app([])


def _isolated(tmp_dir):
    """このPCの本物の設定・キー保管庫を触らないための差し替え。"""
    from PyQt6.QtCore import QSettings
    from ltl_prep.credentials import KeyStore
    from ltl_prep.gui.settings_store import AppSettings
    return (AppSettings(QSettings(str(tmp_dir / "settings.ini"), QSettings.Format.IniFormat)),
            KeyStore(use_os_vault=False))


def _no_store():
    """Store の試用の確認をしない（テストの Windows で本物の Store を呼ばない）。"""
    from ltl_prep.store_license import StoreLicense
    return StoreLicense(loader=lambda: None)


@pytest.fixture
def win(app, tmp_path_factory):
    from ltl_prep.gui.main_window import MainWindow
    settings, keys = _isolated(tmp_path_factory.mktemp("cfg"))
    w = MainWindow(settings=settings, keys=keys, store=_no_store())
    yield w
    w.runner.wait(5000)
    w.close()
    w.deleteLater()


def test_nav_switches_pages(win):
    for key in ("redact", "split", "stamp", "schedule", "rename", "settings", "about"):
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


def test_next_button_stays_in_view(app, win, tmp_path):
    """本文が長く窓が小さくても「進む」ボタンはスクロールせずに見える（下端に固定）。"""
    from PyQt6.QtWidgets import QScrollArea
    win.resize(760, 520)
    win.show()
    win.show_page("stamp")
    page = win.pages["stamp"]
    page.show_result("完了", tmp_path)
    app.processEvents()
    assert not any(isinstance(w, QScrollArea) for w in _ancestors(page.next_button, page))
    assert page.next_button.isVisible()
    top_left = page.next_button.mapTo(page, page.next_button.rect().topLeft())
    assert 0 <= top_left.y() and top_left.y() + page.next_button.height() <= page.height()
    win.hide()


def test_result_turns_next_green_and_quiets_run(win, tmp_path):
    """結果が出ている間は「進む」が緑、実行ボタンは通常の見た目。結果を消すと戻る。"""
    page = win.pages["stamp"]
    assert page.next_button.objectName() == "primary"
    assert not page.run_button.property("quiet")
    page.show_result("完了", tmp_path)
    assert page.run_button.property("quiet")
    page.clear_messages()
    assert not page.run_button.property("quiet")
    assert page.bottom_area.isHidden()


def test_last_step_keeps_run_green(win, tmp_path):
    """次の段階がない画面（ファイル名変換）では、実行ボタンを緑のままにする。"""
    page = win.pages["rename"]
    page.show_result("完了", tmp_path)
    assert not page.run_button.property("quiet")


def _ancestors(w, stop):
    p = w.parentWidget()
    while p is not None and p is not stop:
        yield p
        p = p.parentWidget()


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


def test_startup_makes_no_network_connection(app, monkeypatch, tmp_path):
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
    settings, keys = _isolated(tmp_path)
    for p in ("ollama", "anthropic"):          # Ollama を選んでいても起動時には調べに行かない
        settings.provider = p
    settings.provider = "ollama"
    w = MainWindow(settings=settings, keys=keys, store=_no_store())
    w.show()
    for key in ("redact", "split", "stamp", "schedule", "rename", "settings", "about"):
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


def test_startup_shows_split(win):
    """墨消しは任意の段階なので、起動時は分割の画面を出す。"""
    assert win.current_key() == "split"
    assert win._nav_keys[0] == "redact"


# --- 墨消しの画面 ---------------------------------------------------------------

def _secret_pdf(path):
    import pymupdf
    doc = pymupdf.open()
    for i in range(3):
        p = doc.new_page(width=595, height=842)
        p.insert_text((72, 100), f"SECRET{i + 1}", fontsize=20)
    doc.save(str(path))
    doc.close()


def test_describe_boxes():
    from PyQt6.QtCore import QRectF
    from ltl_prep.gui.pages.redact import describe_boxes
    assert "まだ" in describe_boxes({})
    r = QRectF(0, 0, 10, 10)
    assert describe_boxes({0: [r, r], 2: [r], 1: []}) == "2ページに3か所（1・3ページ）"


def test_redact_canvas_drag_draws_box_in_page_points(app, win, tmp_path):
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest
    src = tmp_path / "s.pdf"
    _secret_pdf(src)
    page = win.pages["redact"]
    win.show_page("redact")
    win.resize(1100, 800)
    win.show()
    assert page.source.set_path(str(src))
    app.processEvents()
    c = page.canvas
    t = c.target_rect()
    assert not t.isEmpty()
    a = QPoint(int(t.left() + t.width() * 0.1), int(t.top() + t.height() * 0.1))
    b = QPoint(int(t.left() + t.width() * 0.5), int(t.top() + t.height() * 0.2))
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=a)
    QTest.mouseMove(c, b)
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=b)
    boxes = page.core_boxes()
    assert len(boxes) == 1 and boxes[0].page == 0
    assert abs(boxes[0].x0 - 59.5) < 3 and abs(boxes[0].y1 - 168.4) < 3   # 595×842 の 10%〜50%・10%〜20%
    # クリック（ほぼ動かさない）は範囲にしない。範囲の上のクリックは選ぶ
    QTest.mouseClick(c, Qt.MouseButton.LeftButton, pos=QPoint(int(t.left() + t.width() * 0.8), int(t.bottom() - 20)))
    assert len(page.core_boxes()) == 1
    QTest.mouseClick(c, Qt.MouseButton.LeftButton, pos=QPoint((a.x() + b.x()) // 2, (a.y() + b.y()) // 2))
    assert c.selected == 0 and page.remove_button.isEnabled()
    page.remove_selected()
    assert page.core_boxes() == []
    page.undo()
    assert len(page.core_boxes()) == 1
    page.stop_loading()


def test_redact_view_is_large_and_zooms(app, win, tmp_path):
    """墨消しのページは既定で幅いっぱいに大きく出し、拡大すると細かく描き直す。拡大中も座標は正しい。"""
    from PyQt6.QtCore import QPoint, QPointF, Qt
    from PyQt6.QtTest import QTest
    from ltl_prep.gui.pages import redact as rp
    src = tmp_path / "z.pdf"
    _secret_pdf(src)
    page = win.pages["redact"]
    win.show_page("redact")
    win.resize(1100, 800)
    win.show()
    assert page.source.set_path(str(src))
    app.processEvents()
    v, c = page.view, page.canvas
    assert v.mode == rp.FIT_WIDTH
    fit_page = v.fit_scale(rp.FIT_PAGE)
    assert v.current_scale() > fit_page * 1.3      # 全体表示より大きい（A4縦は縦に長いため）
    assert c.target_rect().width() > v.viewport().width() * 0.85

    v.set_zoom(3.0)
    app.processEvents()
    assert page.zoom_label.text() == "300%"
    assert c.width() > v.viewport().width() and v.horizontalScrollBar().maximum() > 0
    page._render_timer.stop()
    page._ensure_resolution()
    assert c.image.width() >= min(rp.redact.MAX_VIEW_WIDTH, int(595 * 3.0)) * 0.9   # 拡大に合わせて描き直した

    # 拡大した状態でのドラッグも、ページのポイントで正しく記録される
    t = c.target_rect()
    a = QPoint(int(t.left() + 100 * 3.0), int(t.top() + 50 * 3.0))
    b = QPoint(int(t.left() + 200 * 3.0), int(t.top() + 80 * 3.0))
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=a)
    QTest.mouseMove(c, b)
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=b)
    box = page.core_boxes()[-1]
    assert abs(box.x0 - 100) < 1 and abs(box.y0 - 50) < 1 and abs(box.x1 - 200) < 1 and abs(box.y1 - 80) < 1

    # 段階での拡大・縮小、ページ全体、幅に合わせる
    v.step_zoom(1)
    assert v.current_scale() == 4.0 and not page.zoom_in_button.isEnabled()
    v.set_zoom(1.0, anchor=QPointF(c.target_rect().center()))
    assert v.current_scale() == 1.0
    v.step_zoom(-1)
    assert v.current_scale() == 0.9
    page.fit_page_button.click()
    assert abs(v.current_scale() - v.fit_scale(rp.FIT_PAGE)) < 1e-9
    assert c.height() <= v.viewport().height()
    page.fit_width_button.click()
    assert v.mode == rp.FIT_WIDTH
    page.go_to(2)                                     # 倍率の決め方はページをめくっても保つ
    assert v.mode == rp.FIT_WIDTH and c.image is not None
    page.stop_loading()


def test_redact_page_end_to_end(app, win, tmp_path):
    import pymupdf
    from PyQt6.QtCore import QRectF
    src = tmp_path / "束.pdf"
    _secret_pdf(src)
    before = src.read_bytes()
    page = win.pages["redact"]
    assert not page.run_button.isEnabled()
    assert page.source.set_path(str(src))
    assert page.page_count() == 3 and not page.run_button.isEnabled()   # 範囲がないうちは押せない

    page.go_to(1)
    page.add_box(QRectF(60, 70, 200, 50))            # 2ページ目の SECRET2 を覆う
    assert page.thumbs.item(1).text().endswith("■1")
    assert page.has_unsaved() and page.run_button.isEnabled()
    page.add_box(QRectF(300, 300, 50, 50))
    page.undo()
    assert len(page.core_boxes()) == 1

    page.run_button.click()
    _wait_idle(app, win.runner)
    assert page.error.isHidden(), page.error.text()
    assert not page.has_unsaved()
    out_dir = page.last_output()
    from pathlib import Path
    files = [p.name for p in Path(out_dir).iterdir()]
    assert files == ["束_墨消し.pdf"]
    assert src.read_bytes() == before
    with pymupdf.open(str(Path(out_dir) / files[0])) as doc:
        assert "SECRET1" in doc[0].get_text() and doc[1].get_text().strip() == ""

    page.next_button.click()                         # 分割の画面へ、書き出したPDFを渡す
    assert win.current_key() == "split"
    assert win.pages["split"].source.path() == os.path.normpath(str(Path(out_dir) / files[0]))
    page.stop_loading()
    win.pages["split"].grid.stop_loading()


def test_redact_unsaved_asks_before_close(app, win, tmp_path, _no_modal_dialogs):
    from PyQt6.QtCore import QRectF
    src = tmp_path / "u.pdf"
    _secret_pdf(src)
    page = win.pages["redact"]
    page.source.set_path(str(src))
    page.add_box(QRectF(10, 10, 50, 50))
    win.close()
    assert any("墨消し" in q for q in _no_modal_dialogs)


def test_redact_drop_other_pdf_asks(app, win, tmp_path, _no_modal_dialogs):
    from PyQt6.QtCore import QRectF
    a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
    _secret_pdf(a)
    _secret_pdf(b)
    page = win.pages["redact"]
    page.source.set_path(str(a))
    page.add_box(QRectF(10, 10, 50, 50))
    assert page.set_source_guarded(str(b))
    assert _no_modal_dialogs and page.core_boxes() == []   # 「はい」で開き直すと範囲は消える
    page.stop_loading()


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


# --- 設定 -------------------------------------------------------------------------

def test_app_settings_validate(tmp_path, app):
    settings, _ = _isolated(tmp_path)
    assert settings.provider == "anthropic"
    assert settings.model("anthropic") == "claude-sonnet-5-5"
    settings.provider = "google"
    settings.set_model("google", " gemini-x.1 ")
    assert settings.model("google") == "gemini-x.1"
    with pytest.raises(ValueError):
        settings.provider = "evil"
    with pytest.raises(ValueError):
        settings.set_model("google", "a/b?c")
    # 保存ファイルを書き換えられても、おかしな値は使わない
    settings.q.setValue("ai/provider", "evil")
    settings.q.setValue("ai/model/openai", "x y/../")
    assert settings.provider == "anthropic"
    assert settings.model("openai") == "gpt-6.2-sol"


def test_settings_never_stores_keys(tmp_path, app, win):
    page = win.pages["settings"]
    page.provider_combo.setCurrentIndex(page.provider_combo.findData("openai"))
    page.key_edit.setText("sk-secret-123")
    page._save_key()
    assert win.keys.get("openai") == "sk-secret-123"
    assert page.key_edit.text() == ""                  # 入力欄に残さない
    assert "sk-secret" not in page.key_status.text()
    win.settings.q.sync()
    ini = __import__("pathlib").Path(win.settings.q.fileName()).read_text(encoding="utf-8")
    assert "sk-secret" not in ini
    page._delete_key()
    assert win.keys.get("openai") == ""


def _bedrock_key(hours_left=3):
    import base64
    import datetime as dt
    signed = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)
    url = ("bedrock.amazonaws.com/?Action=CallWithBearerToken"
           "&X-Amz-Credential=AKIA%2F20261206%2Fap-northeast-1%2Fbedrock%2Faws4_request"
           f"&X-Amz-Date={signed:%Y%m%dT%H%M%SZ}&X-Amz-Expires={(hours_left + 1) * 3600}&Version=1")
    return "bedrock-api-key-" + base64.b64encode(url.encode()).decode().rstrip("=")


def test_settings_bedrock_short_key(app, win):
    page = win.pages["settings"]
    page.provider_combo.setCurrentIndex(page.provider_combo.findData("bedrock"))
    assert page.remember.isHidden()
    page.key_edit.setText("ABSKlongtermkey")
    page._save_key()
    assert not page.settings_error.isHidden() and "長期キー" in page.settings_error.text()
    assert win.keys.get("bedrock") == ""
    page.key_edit.setText(_bedrock_key())
    page._save_key()
    assert "ap-northeast-1" in page.key_status.text() and "あと" in page.key_status.text()


def test_settings_ollama_hides_key(app, win):
    page = win.pages["settings"]
    page.provider_combo.setCurrentIndex(page.provider_combo.findData("ollama"))
    assert page.key_edit.isHidden() and not page.ollama_search.isHidden()
    assert win.settings.provider == "ollama"


def test_settings_lmstudio_hides_key_and_explains(app, win):
    page = win.pages["settings"]
    page.provider_combo.setCurrentIndex(page.provider_combo.findData("lmstudio"))
    assert page.key_edit.isHidden() and not page.ollama_search.isHidden()
    assert "Serve on Local Network" in page.dest_label.text() and "1234" in page.dest_label.text()
    assert win.settings.provider == "lmstudio"
    page.model_combo.setCurrentText("google/gemma-4-26b-a4b")
    page._save_model()
    assert win.settings.model("lmstudio") == "google/gemma-4-26b-a4b"


def test_settings_bad_model_shows_error(app, win):
    page = win.pages["settings"]
    page.model_combo.setCurrentText("bad model!")
    page._save_model()
    assert not page.settings_error.isHidden()
    assert win.settings.model("anthropic") == "claude-sonnet-5-5"


# --- 証拠説明書 ---------------------------------------------------------------------

def _numbered_folder(tmp_path, names=("甲001.pdf", "甲002-1.pdf", "甲002-2.pdf", "メモ.pdf")):
    from conftest import make_pdf
    d = tmp_path / "束_番号付"
    d.mkdir()
    for n in names:
        make_pdf(d / n, text=n)
    return d


def test_schedule_page_loads_rows(app, win, tmp_path):
    d = _numbered_folder(tmp_path)
    page = win.pages["schedule"]
    page.accept_input(str(d))
    assert [page.cell(r, "evidence_number") for r in range(page.table.rowCount())] == \
        ["甲001", "甲002-1", "甲002-2", ""]
    assert page.cell(3, "remark") == "号証を読めません"
    assert page.run_button.isEnabled() and page.read_button.isEnabled()
    assert not page.has_unsaved()
    # 標目が空の行すべてが対象。選べば選んだ行だけ
    assert page.ai_target_rows() == [0, 1, 2, 3]
    page.table.selectRow(1)
    assert page.ai_target_rows() == [1]


def test_schedule_preview_follows_selection(app, win, tmp_path, monkeypatch):
    from conftest import make_pdf
    d = _numbered_folder(tmp_path)
    make_pdf(d / "甲003.pdf", pages=3, text="三")
    page = win.pages["schedule"]
    page.accept_input(str(d))
    pv = page.preview
    assert pv.path() == "" and not pv.open_button.isEnabled()
    r = [page.cell(i, "evidence_number") for i in range(page.table.rowCount())].index("甲003")
    page.table.setCurrentCell(r, 1)
    assert pv.path() == page.row_path(r) and pv.page_count() == 3 and pv.page() == 0
    assert not pv.prev_button.isEnabled() and pv.next_button.isEnabled()
    pv.next_button.click()
    pv.next_button.click()
    assert pv.page() == 2 and not pv.next_button.isEnabled()
    w0 = pv.image.pixmap().width()
    pv.zoom_in_button.click()
    assert pv.image.pixmap().width() > w0
    # 別の行を選ぶと1ページ目から
    page.table.setCurrentCell(0, 1)
    assert pv.path() == page.row_path(0) and pv.page() == 0
    # 「PDFを開く」はいつものビューアで開くだけ
    opened = []
    monkeypatch.setattr("ltl_prep.gui.preview.QDesktopServices.openUrl", lambda url: opened.append(url))
    pv.open_button.click()
    assert [Path(u.toLocalFile()) for u in opened] == [Path(page.row_path(0))]
    # 隠せる
    page.preview_button.click()
    assert pv.isHidden() and page.preview_button.text() == "プレビューを表示"
    page.preview_button.click()
    assert not pv.isHidden()
    # 読み込み直すと消える
    page.load_folder(str(d))
    assert pv.path() == ""


def test_preview_does_not_open_non_pdf(app, tmp_path, monkeypatch):
    from ltl_prep.gui.preview import PdfPreview
    exe = tmp_path / "x.exe"
    exe.write_bytes(b"MZ")
    pv = PdfPreview()
    pv.set_pdf(str(exe))
    opened = []
    monkeypatch.setattr("ltl_prep.gui.preview.QDesktopServices.openUrl", lambda url: opened.append(url))
    pv.open_external()
    assert opened == [] and pv.image.text() == "このPDFは表示できません"


def test_schedule_ai_requires_key(app, win, tmp_path):
    page = win.pages["schedule"]
    page.accept_input(str(_numbered_folder(tmp_path)))
    win.settings.read_mode = "ai"
    page.read_button.click()
    assert not page.error.isHidden() and "APIキー" in page.error.text()


def test_pdf_read_defaults_to_ocr(app, win, tmp_path, monkeypatch):
    from ltl_prep.core import schedule_local as sl
    page = win.pages["schedule"]
    page.accept_input(str(_numbered_folder(tmp_path)))
    assert win.settings.read_mode == "ocr"
    page.refresh_destination()
    assert "OCR" in page.dest_label.text()
    called = []
    monkeypatch.setattr(sl, "draft_many", lambda paths, **k: called.append(paths) or [])
    page.read_button.click()
    _wait_idle(app, win.runner)
    assert called and page.error.isHidden()   # AIのキーがなくても OCR で読める


def test_settings_read_mode_hides_ai_panel(app, win):
    page = win.pages["settings"]
    win.show_page("settings")
    assert page.read_mode() == "ocr" and page.ai_box.isHidden()
    page.mode_combo.setCurrentIndex(page.mode_combo.findData("ai"))
    assert win.settings.read_mode == "ai" and not page.ai_box.isHidden()
    page.mode_combo.setCurrentIndex(page.mode_combo.findData("ocr"))
    assert win.settings.read_mode == "ocr" and page.ai_box.isHidden()


def test_no_button_ends_with_ellipsis(app, win):
    from PyQt6.QtWidgets import QAbstractButton
    for page in win.pages.values():
        for b in page.findChildren(QAbstractButton):
            assert not b.text().endswith(("…", "...")), b.text()


def test_schedule_ai_fills_and_reports(app, win, tmp_path, monkeypatch):
    import json
    from ltl_prep.ai import batch, http
    page = win.pages["schedule"]
    page.accept_input(str(_numbered_folder(tmp_path)))
    replies = iter([
        {"content": [{"type": "text", "text": json.dumps(
            {"title": "契約書", "author": "甲野", "date": "2023年4月1日", "purpose": "契約の成立"},
            ensure_ascii=False)}]},
        {"content": [{"type": "text", "text": "壊れた返事"}]},
    ])

    def fake_send(*a, **k):
        try:
            return next(replies)
        except StopIteration:
            raise http.AuthError("401") from None
    orig = batch.read_fields
    monkeypatch.setattr(batch, "read_fields", lambda *a, **k: orig(*a, send=fake_send, **k))
    assert page.start_ai([0, 1, 2], "anthropic", "claude-sonnet-5-5", "k")
    assert page.cancel_button.isVisibleTo(page)
    _wait_idle(app, win.runner)
    assert [page.cell(0, k) for k in ("title", "date", "author", "purpose")] == \
        ["契約書", "R5.4.1", "甲野", "契約の成立"]
    assert page.cell(1, "remark") == "読み取り失敗（AIの返答が形式外）"
    assert page.cell(2, "title") == ""
    assert not page.error.isHidden() and "APIキーが無効" in page.error.text() and "1件" in page.error.text()
    assert page.has_unsaved()
    assert page.cancel_button.isHidden()


def test_schedule_ai_shows_service_reason(app, win, tmp_path, monkeypatch):
    from ltl_prep.ai import batch, http
    page = win.pages["schedule"]
    page.accept_input(str(_numbered_folder(tmp_path)))

    def fake_send(*a, **k):
        raise http.ServiceError("AIサービス側でエラーが起きました（HTTP 503：overloaded）。", 503)
    orig = batch.read_fields
    monkeypatch.setattr(batch, "read_fields", lambda *a, **k: orig(*a, send=fake_send, **k))
    assert page.start_ai([0, 1], "anthropic", "claude-sonnet-5-5", "k")
    _wait_idle(app, win.runner)
    assert page.cell(0, "remark") == "読み取り失敗（AIサービスのエラー）"
    assert not page.error.isHidden() and "overloaded" in page.error.text()
    assert page.error.text().count("overloaded") == 1   # 同じ理由は1回だけ


def test_schedule_local_fills_empty_cells_and_marks_unsure(app, win, tmp_path, monkeypatch):
    from ltl_prep.core import schedule_local as sl
    page = win.pages["schedule"]
    page.accept_input(str(_numbered_folder(tmp_path)))
    assert page.read_button.isEnabled()
    page.set_cell(1, "author", "手で入れた作成者")

    def fake_many(paths, progress=None, should_stop=lambda: False, paper_remark=True):
        d0 = sl.Draft("領収書", "2024年3月15日", "株式会社山田商事", "支払の事実", sure={"title", "purpose"})
        d1 = sl.Draft("請求書", "", "株式会社東西物産", "請求の事実", sure={"title", "author", "purpose"})
        return [sl.DraftResult(paths[0], d0), sl.DraftResult(paths[1], d1),
                sl.DraftResult(paths[2], None, "パスワードで保護されたPDFのため読み取れません。")]
    monkeypatch.setattr(sl, "draft_many", fake_many)
    assert page.start_local([0, 1, 2])
    _wait_idle(app, win.runner)
    assert [page.cell(0, k) for k in ("title", "date", "author", "purpose")] == \
        ["領収書", "2024年3月15日", "株式会社山田商事", "支払の事実"]
    assert page.guessed_keys(0) == {"date", "author"}          # 確かでない欄だけ黄色
    assert page.cell(1, "author") == "手で入れた作成者"        # 入力済みの欄は上書きしない
    assert page.cell(1, "date") == "" and page.guessed_keys(1) == set()
    assert "パスワード" in page.cell(2, "remark")
    assert "黄色の2欄" in win.statusBar().currentMessage()
    # 人が直すと色が消える
    page.set_cell(0, "author", "株式会社山田商事（本店）")
    assert page.guessed_keys(0) == {"date"}
    assert page.cancel_button.isHidden() and page.read_button.isEnabled()


def test_close_asks_when_unsaved(app, win, tmp_path, _no_modal_dialogs):
    page = win.pages["schedule"]
    page.accept_input(str(_numbered_folder(tmp_path, ("甲001.pdf",))))
    page.set_cell(0, "title", "請求書")
    win.close()
    assert any("書き出していません" in t for t in _no_modal_dialogs)


def test_schedule_export_and_forward(app, win, tmp_path):
    import openpyxl
    d = _numbered_folder(tmp_path, ("甲001.pdf", "甲002.pdf"))
    page = win.pages["schedule"]
    page.accept_input(str(d))
    page.set_cell(0, "title", '=HYPERLINK("x")')
    page.set_cell(0, "date", "2024年3月15日")
    page.set_cell(1, "title", "領収書")
    assert page.has_unsaved()
    page.run_button.click()
    _wait_idle(app, win.runner)
    assert page.error.isHidden(), page.error.text()
    assert not page.has_unsaved()
    out = __import__("pathlib").Path(page.last_output())
    assert out.name == "束_番号付_証拠説明書"
    ws = openpyxl.load_workbook(out / "証拠説明書.xlsx").active
    assert ws["A12"].value == "甲001" and ws["C12"].value == "R6.3.15"
    assert ws["B12"].data_type == "s"                  # 数式として扱わない
    assert sorted(p.name for p in d.iterdir()) == ["甲001.pdf", "甲002.pdf"]   # 元フォルダは変えない

    page.next_button.click()
    assert win.current_key() == "rename"
    rp = win.pages["rename"]
    assert rp.folder.path() == str(d)
    assert rp.schedule_file.path() == str(out / "証拠説明書.xlsx")


def test_schedule_cancel(app, win, tmp_path, monkeypatch):
    import threading
    from ltl_prep.ai import batch
    page = win.pages["schedule"]
    page.accept_input(str(_numbered_folder(tmp_path)))
    gate = threading.Event()

    def slow_send(*a, **k):
        gate.wait(5)
        return {"content": [{"type": "text", "text": "{}"}]}
    orig = batch.read_fields
    monkeypatch.setattr(batch, "read_fields", lambda *a, **k: orig(*a, send=slow_send, **k))
    page.start_ai([0, 1, 2], "anthropic", "m", "k")
    page.cancel_button.click()
    gate.set()
    _wait_idle(app, win.runner)
    assert "中止" in win.statusBar().currentMessage()


def test_send_confirm_dialog_lists_files(app, tmp_path):
    from ltl_prep.gui.pages.schedule import SendConfirmDialog
    d = _numbered_folder(tmp_path, ("甲001.pdf",))
    dlg = SendConfirmDialog(None, "openai", "gpt-6.2-sol", [("甲001", str(d / "甲001.pdf"))])
    assert dlg.list.count() == 1 and "1ページ目" in dlg.list.item(0).text()
    assert dlg.preview.pixmap() is not None and not dlg.preview.pixmap().isNull()
    dlg_local = SendConfirmDialog(None, "ollama", "gemma3", [("甲001", str(d / "甲001.pdf"))])
    assert dlg_local.send_button.text() == "読み取る"
    dlg_lms = SendConfirmDialog(None, "lmstudio", "google/gemma-4-26b-a4b", [("甲001", str(d / "甲001.pdf"))])
    assert dlg_lms.send_button.text() == "読み取る"


# --- ファイル名変換 -----------------------------------------------------------------

def _rename_folder(tmp_path):
    from conftest import make_pdf
    d = tmp_path / "番号付"
    d.mkdir()
    for n in ("甲001-1.pdf", "甲001-2.pdf", "甲002.pdf", "甲003.pdf"):
        make_pdf(d / n, text=n)
    return d


def _status_column(page):
    return [page.table.item(r, 4).text() for r in range(page.table.rowCount())]


def test_rename_page_preview_from_paste(app, win, tmp_path):
    page = win.pages["rename"]
    page.folder.set_path(str(_rename_folder(tmp_path)))
    page.text.setPlainText("号証\t標目\n甲1-1~2\t請求書\n甲2\t領収書\n甲2\t重複\n甲9\t写真")
    page._timer.stop()
    page.refresh_preview()
    assert [page.table.item(r, 0).text() for r in range(page.table.rowCount())] == \
        ["甲001-1~2", "甲002", "甲002", "甲009", "甲003"]
    assert _status_column(page) == ["結合する", "名前を変える", "重複", "PDFなし", "対象外"]
    assert "書き出し 2件" in page.summary.text() and "要確認 2件" in page.summary.text()
    assert page.run_button.isEnabled()


def test_rename_page_needs_both_inputs(app, win, tmp_path):
    page = win.pages["rename"]
    page.folder.set_path(str(_rename_folder(tmp_path)))
    assert not page.run_button.isEnabled()
    assert "両方がそろう" in page.summary.text()


def test_rename_page_folder_warnings(app, win, tmp_path):
    from conftest import make_pdf
    page = win.pages["rename"]
    empty = tmp_path / "空"
    empty.mkdir()
    page.folder.set_path(str(empty))
    assert not page.folder_warn.isHidden() and "PDFがありません" in page.folder_warn.text()
    raw = tmp_path / "番号なし"
    raw.mkdir()
    make_pdf(raw / "スキャン.pdf")
    page.folder.set_path(str(raw))
    assert "番号を付けていなければ" in page.folder_warn.text()


def test_rename_page_reads_schedule_file(app, win, tmp_path):
    import openpyxl
    page = win.pages["rename"]
    page.folder.set_path(str(_rename_folder(tmp_path)))
    xlsx = tmp_path / "説明書.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["号証", "標目"])
    ws.append(["甲2", "領収書"])
    wb.save(xlsx)
    page.schedule_file.set_path(str(xlsx))
    assert page.text.toPlainText() == "甲2\t領収書"
    assert _status_column(page)[0] == "名前を変える"
    bad = tmp_path / "壊れ.xlsx"
    bad.write_bytes(b"not a zip")
    page.schedule_file.set_path(str(bad))
    assert not page.error.isHidden() and "読み込めませんでした" in page.error.text()


def test_rename_page_end_to_end(app, win, tmp_path):
    d = _rename_folder(tmp_path)
    before = sorted(p.name for p in d.iterdir())
    page = win.pages["rename"]
    page.folder.set_path(str(d))
    page.text.setPlainText("甲1-1~2\t請求書\n甲2\t領収書")
    page._timer.stop()
    page.refresh_preview()
    page.run_button.click()
    _wait_idle(app, win.runner)
    assert page.error.isHidden(), page.error.text()
    out = __import__("pathlib").Path(page.last_output())
    assert sorted(p.name for p in out.iterdir()) == ["甲001-1~2 請求書.pdf", "甲002 領収書.pdf"]
    assert sorted(p.name for p in d.iterdir()) == before
    assert page.next_button.isHidden()


# --- 4つの画面を通しで ---------------------------------------------------------------

def test_full_workflow_split_to_submission(app, win, tmp_path, monkeypatch):
    """分割 → 番号付与 → 証拠説明書（AIは偽物）→ ファイル名変換 を「次へ」でつないで通す。"""
    import json
    from pathlib import Path
    from conftest import make_pdf
    from ltl_prep.ai import batch

    src = tmp_path / "スキャン束.pdf"
    make_pdf(src, pages=5, text="頁")
    before = src.read_bytes()

    split_page = win.pages["split"]
    split_page.source.set_path(str(src))
    _wait_thumbs(app, split_page.grid)
    for m in (1, 2, 4):            # 1 / 2 / 3-4 / 5 ページの4ファイル
        split_page.grid.toggle(m)
    split_page.run_button.click()
    _wait_idle(app, win.runner)
    split_page.next_button.click()

    stamp_page = win.pages["stamp"]
    assert win.current_key() == "stamp" and stamp_page.list.count() == 4
    _select(stamp_page, 2)
    stamp_page._set_branch(True)   # 2件目と3件目を 甲002-1 / 甲002-2 に
    stamp_page.run_button.click()
    _wait_idle(app, win.runner)
    assert stamp_page.error.isHidden(), stamp_page.error.text()
    stamp_page.next_button.click()

    sched = win.pages["schedule"]
    assert win.current_key() == "schedule"
    assert [sched.cell(r, "evidence_number") for r in range(sched.table.rowCount())] == \
        ["甲001", "甲002-1", "甲002-2", "甲003"]
    titles = iter(["契約書", "写真", "写真", "通知書"])

    def fake_send(*a, **k):
        body = {"title": next(titles), "author": "甲野", "date": "2025年1月10日", "purpose": "事実"}
        return {"content": [{"type": "text", "text": json.dumps(body, ensure_ascii=False)}]}
    orig = batch.read_fields
    monkeypatch.setattr(batch, "read_fields", lambda *a, **k: orig(*a, send=fake_send, **k))
    sched.start_ai([0, 1, 2, 3], "anthropic", "claude-sonnet-5-5", "k")
    _wait_idle(app, win.runner)
    sched.run_button.click()
    _wait_idle(app, win.runner)
    assert sched.error.isHidden(), sched.error.text()
    sched.next_button.click()

    ren = win.pages["rename"]
    assert win.current_key() == "rename"
    assert ren.text.toPlainText().splitlines() == \
        ["甲001\t契約書", "甲002-1\t写真", "甲002-2\t写真", "甲003\t通知書"]
    # 枝番の2件を1つにまとめたいときは、ここで号証を範囲表記に直す
    ren.text.setPlainText("甲001\t契約書\n甲002-1~2\t写真\n甲003\t通知書")
    ren._timer.stop()
    ren.refresh_preview()
    ren.run_button.click()
    _wait_idle(app, win.runner)
    assert ren.error.isHidden(), ren.error.text()
    out = Path(ren.last_output())
    assert sorted(p.name for p in out.iterdir()) == \
        ["甲001 契約書.pdf", "甲002-1~2 写真.pdf", "甲003 通知書.pdf"]
    assert src.read_bytes() == before


# --- このソフトについて ------------------------------------------------------------

def test_about_shows_version_and_licenses(app, win):
    from ltl_prep import __version__
    from ltl_prep.gui.pages.about import source_url
    win.show()
    win.show_page("about")
    app.processEvents()
    page = win.pages["about"]
    assert page.source_label.text() == source_url() == (
        f"https://github.com/leantechlibrary-coder/LTL-Evidence-Prep-Tool/tree/v{__version__}")
    agpl = page._texts["LICENSE.txt"].toPlainText()
    third = page._texts["THIRDPARTY_LICENSES.txt"].toPlainText()
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in agpl
    assert "第三者ライセンス一覧" in third and "PyQt6 6.12.1" in third
    assert not page.run_button.isVisible()


def test_about_shows_disclaimer_manual_and_readme(app, win):
    """番号付与ツールの About と同じく、動作環境・免責事項・操作説明書・README を見られる。"""
    from ltl_prep.gui.pages.about import DISCLAIMER, source_url
    win.show()
    win.show_page("about")
    app.processEvents()
    page = win.pages["about"]
    assert page.tabs.tabText(0) == "動作環境・免責事項"
    about = page._texts["about"].toPlainText()
    for part in ("【動作環境】", "Windows 10 / 11 (64bit)", "【重要】", "【免責事項】", "現状有姿（AS IS）",
                 "一切の責任を負いません", "【開発・販売】", "Lean Tech Library", "操作説明書・README"):
        assert part in about, part
    manual = page._texts["manual.txt"].toPlainText()
    readme = page._texts["readme.txt"].toPlainText()
    for part in ("墨消し", "PDF分割", "証拠番号付与", "証拠説明書", "ファイル名変換", "設定"):
        assert part in manual, part
    # README の差し込み欄は埋まっている
    assert "{" not in readme and DISCLAIMER in readme and source_url() in readme


def test_guide_mentions_only_buttons_that_exist():
    """操作説明書に書いたボタン名が、画面のコードに実在する（名前を変えたら説明書も直す）。"""
    import re
    from importlib import resources
    manual = (resources.files("ltl_prep") / "guide" / "manual.txt").read_text(encoding="utf-8")
    code = "".join(p.read_text(encoding="utf-8")
                   for p in (resources.files("ltl_prep") / "gui").rglob("*.py"))
    for name in set(re.findall(r"「([^」]+)」", manual)):
        if name.startswith(("2024", "甲", "R6", "_2", "束", "〇〇", "1 PDF")):
            continue
        assert name in code, name


def test_about_reports_missing_license_file():
    from ltl_prep.gui.pages.about import read_license
    assert "見つかりません" in read_license("NO_SUCH_FILE.txt")


def test_schedule_preview_is_wide_and_remembered(app, win, tmp_path):
    from ltl_prep.gui.settings_store import PREVIEW_SHARE_DEFAULT
    from ltl_prep.gui.widgets import GRIP_TIP, GripHandle
    page = win.pages["schedule"]
    win.resize(1200, 700)
    win.show()
    win.show_page("schedule")
    app.processEvents()
    sizes = page.splitter.sizes()
    assert abs(sizes[1] * 100 / sum(sizes) - PREVIEW_SHARE_DEFAULT) <= 2   # 既定は広め
    handle = page.splitter.handle(1)
    assert isinstance(handle, GripHandle) and handle.toolTip() == GRIP_TIP
    from PyQt6.QtCore import Qt
    assert handle.cursor().shape() == Qt.CursorShape.SplitHCursor
    # 動かした割合を覚える
    total = sum(sizes)
    page.splitter.setSizes([total - total * 30 // 100, total * 30 // 100])
    page._remember_preview_share()
    assert 28 <= win.settings.preview_share <= 32


def test_preview_share_setting_is_checked(win):
    s = win.settings
    s.q.setValue("schedule/preview_share", "abc")
    assert s.preview_share == 45
    s.q.setValue("schedule/preview_share", 99)
    assert s.preview_share == 45
    s.preview_share = 5
    assert s.preview_share == 20


# --- Store の試用 ---------------------------------------------------------------

class _FakeStore:
    available = True

    def __init__(self):
        self.reads = 0
        self.purchases = []

    def read(self, done):
        self.reads += 1

    def watch(self, changed):
        pass

    def purchase(self, hwnd, done):
        self.purchases.append(hwnd)


def test_trial_shows_days_left_and_buy_button(app, tmp_path, _no_modal_dialogs):
    from ltl_prep.gui.main_window import MainWindow
    from ltl_prep.store_license import LicenseState
    settings, keys = _isolated(tmp_path)
    store = _FakeStore()
    w = MainWindow(settings=settings, keys=keys, store=store)
    assert store.reads == 1                       # 起動時に読む
    w.license_read.emit(LicenseState("trial", 12))
    assert w.license_label.text() == "試用版：残り 12 日"
    assert not w.license_label.isHidden() and not w.buy_button.isHidden()
    assert w.nav.isEnabled() and w.stack.isEnabled()
    w.buy_button.click()
    assert len(store.purchases) == 1 and not w.buy_button.isEnabled()
    w.purchase_done.emit("purchased")             # 購入したら読み直す
    assert store.reads == 2 and w.buy_button.isEnabled()
    w.license_read.emit(LicenseState("full"))
    assert w.license_label.isHidden() and w.buy_button.isHidden()
    assert _no_modal_dialogs == []
    w.close()
    w.deleteLater()


def test_expired_trial_locks_work_and_offers_purchase(app, tmp_path, _no_modal_dialogs):
    from ltl_prep.gui.main_window import MainWindow
    from ltl_prep.store_license import LicenseState
    settings, keys = _isolated(tmp_path)
    store = _FakeStore()
    w = MainWindow(settings=settings, keys=keys, store=store)
    w.license_read.emit(LicenseState("expired"))
    assert not w.nav.isEnabled() and not w.stack.isEnabled()
    assert not w.buy_button.isHidden()
    assert len(_no_modal_dialogs) == 1 and "試用期間" in _no_modal_dialogs[0]
    assert len(store.purchases) == 1              # 「はい」で購入の画面へ
    w.license_read.emit(LicenseState("expired"))  # 同じ案内を何度も出さない
    assert len(_no_modal_dialogs) == 1
    w.license_read.emit(LicenseState("full"))     # 購入後は使える
    assert w.nav.isEnabled() and w.stack.isEnabled()
    w.close()
    w.deleteLater()


def test_unknown_license_keeps_app_usable(app, tmp_path, _no_modal_dialogs):
    from ltl_prep.gui.main_window import MainWindow
    from ltl_prep.store_license import LicenseState
    settings, keys = _isolated(tmp_path)
    w = MainWindow(settings=settings, keys=keys, store=_FakeStore())
    w.license_read.emit(LicenseState("unknown"))
    assert w.nav.isEnabled() and w.license_label.isHidden() and w.buy_button.isHidden()
    w.close()
    w.deleteLater()



def test_schedule_folder_locked_while_reading(app, win, tmp_path, monkeypatch):
    """読み取り中はフォルダを替えられず、終わっても落ちない（レビュー H4）。"""
    import threading
    from ltl_prep.ai import batch
    page = win.pages["schedule"]
    first = _numbered_folder(tmp_path)
    page.accept_input(str(first))
    other = tmp_path / "other"
    other.mkdir()
    _numbered_folder(other, ("甲001.pdf",))
    gate = threading.Event()

    def slow_send(*a, **k):
        gate.wait(5)
        return {"content": [{"type": "text", "text": "{}"}]}
    orig = batch.read_fields
    monkeypatch.setattr(batch, "read_fields", lambda *a, **k: orig(*a, send=slow_send, **k))
    page.start_ai([0, 1, 2], "anthropic", "m", "k")
    assert not page.folder.isEnabled()
    page.accept_input(str(other))
    assert page.table.rowCount() == 4 and "読み取りが終わってから" in page.error.text()
    gate.set()
    _wait_idle(app, win.runner)
    assert page.folder.isEnabled()


def test_excepthook_keeps_app_running(app, monkeypatch):
    """画面側の想定外の例外は知らせるだけで、プロセスを止めない（レビュー H4・M2）。"""
    from ltl_prep.gui import app as app_mod
    shown = []
    monkeypatch.setattr(app_mod.QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
    try:
        raise ValueError("boom")
    except ValueError as e:
        app_mod._excepthook(type(e), e, e.__traceback__)
    assert shown and "ValueError" in shown[0]



def test_schedule_local_adds_paper_remark_and_keeps_notes(app, win, tmp_path, monkeypatch):
    """「紙を電子化」は備考に足す（号証の重複の注意は消さない）。データの書類は備考を黄色に（OCR改善）。"""
    from PyQt6.QtCore import Qt
    from ltl_prep.core import schedule_local as sl
    page = win.pages["schedule"]
    page.accept_input(str(_numbered_folder(tmp_path)))
    page.set_cell(0, "remark", "同じ号証のPDFが複数あります（要確認）")

    def fake_many(paths, progress=None, should_stop=lambda: False, paper_remark=True):
        d0 = sl.Draft("領収書", remark="紙を電子化、R6.3頃作成", scanned=True)
        d1 = sl.Draft("請求書", scanned=False, notes={"remark": "もともとデータの書類と判断し"})
        return [sl.DraftResult(paths[0], d0), sl.DraftResult(paths[1], d1)]
    monkeypatch.setattr(sl, "draft_many", fake_many)
    assert page.start_local([0, 1])
    _wait_idle(app, win.runner)
    assert page.cell(0, "remark") == "同じ号証のPDFが複数あります（要確認）、紙を電子化、R6.3頃作成"
    assert page.cell(1, "remark") == ""
    assert page.table.item(1, 6).data(Qt.ItemDataRole.UserRole + 2)   # 備考が黄色


def test_schedule_form_column_and_confirm(app, win, tmp_path, monkeypatch):
    """原本・写しの欄の値が書き出しに入る。黄色・空の欄があれば書き出す前に聞く（OCR改善）。"""
    page = win.pages["schedule"]
    page.accept_input(str(_numbered_folder(tmp_path, ("甲001.pdf",))))
    page.set_cell(0, "title", "売買契約書")
    page.set_cell(0, "form", "原本")
    items = page.items()
    assert items[0].form == "原本"
    asked = []
    monkeypatch.setattr(page, "confirm_write", lambda g, e: asked.append((g, e)) or False)
    page.run()
    assert asked == [(0, 3)]
    page.set_cell(0, "form", "でたらめ")
    assert page.items()[0].form == ""


def test_schedule_merge_and_split_branch_rows(app, win, tmp_path):
    from ltl_prep.gui.pages import schedule as schedule_page
    d = _numbered_folder(tmp_path, names=("甲001.pdf", "甲002-1.pdf", "甲002-2.pdf", "甲002-3.pdf"))
    page = win.pages["schedule"]
    page.accept_input(str(d))
    page.set_cell(1, "title", "領収書")
    page.set_cell(2, "title", "領収書")
    page.set_cell(1, "date", "R6.3.1")
    page.set_cell(3, "date", "R6.5.1")
    page._dirty = False
    # 枝番でない行が混じるとまとめない
    assert not page.merge_rows([0, 1])
    assert page.table.rowCount() == 4
    assert page.merge_rows([1, 2, 3])
    assert [page.cell(r, "evidence_number") for r in range(page.table.rowCount())] == ["甲001", "甲002-1~3"]
    assert page.cell(1, "title") == "領収書" and page.cell(1, "date") == "R6.3.1～R6.5.1"
    assert page.row_path(1).endswith("甲002-1.pdf") and "ほか2件" in page.cell(1, "file")
    assert page.table.item(1, 3).data(schedule_page.ROLE_GUESS)        # 日付が違った → 黄色
    assert page.has_unsaved()
    assert [it.evidence_number for it in page.items()] == ["甲001", "甲002-1~3"]
    # 分けると元の3行に戻る
    assert page.split_rows([1])
    assert [page.cell(r, "evidence_number") for r in range(page.table.rowCount())] == \
        ["甲001", "甲002-1", "甲002-2", "甲002-3"]
    assert page.cell(3, "date") == "R6.5.1"
    assert not page.split_rows([0])




def test_schedule_choosing_form_drops_paper_scan_remark(app, win, tmp_path):
    d = _numbered_folder(tmp_path, names=("甲001.pdf", "甲002.pdf"))
    page = win.pages["schedule"]
    page.accept_input(str(d))
    page.set_cell(0, "remark", "紙を電子化、R6.3頃作成")
    page.set_cell(0, "form", "原本")
    assert page.cell(0, "remark") == "R6.3頃作成"
    # 原本・写しを選んだ行には、読み取りでも「紙を電子化」を足さない
    from ltl_prep.core import schedule_local as sl
    page.set_cell(1, "form", "写し")
    page._fill_remark(1, sl.Draft("領収書", remark="紙を電子化", scanned=True))
    assert page.cell(1, "remark") == ""
