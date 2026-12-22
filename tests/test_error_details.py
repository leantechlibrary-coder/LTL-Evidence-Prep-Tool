"""想定外のエラーの「詳細をコピー」（gui/error_details.py）。"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox

from ltl_prep import __version__
from ltl_prep.gui import app as app_mod
from ltl_prep.gui import error_details as ed
from ltl_prep.gui.pages.base import Page
from ltl_prep.gui.worker import Job, describe_error

SECRET = r"C:\Users\yamada\事件\甲001 契約書.pdf sk-SECRET"


@pytest.fixture(scope="module")
def app():
    return app_mod.create_app(["test"])


def _raised(exc: BaseException) -> BaseException:
    secret_value = SECRET   # noqa: F841 — 変数の中身が詳細に入らないことも見る
    try:
        raise exc
    except type(exc) as e:
        return e


def test_details_have_only_version_type_and_places():
    text = ed.describe(_raised(KeyError(SECRET)))
    lines = text.splitlines()
    assert lines[:2] == [f"LTL 書証準備ツール {__version__}", "エラーの種類：KeyError"]
    assert lines[-1].split(":")[0].strip() == __name__ and lines[-1].endswith(" _raised")
    for part in ("yamada", "契約書", "SECRET", ".py", "/", "\\"):
        assert part not in text


def test_places_are_limited_to_the_nearest():
    def deep(n):
        return deep(n - 1) if n else 1 / 0
    try:
        deep(50)
    except ZeroDivisionError as e:
        assert len(ed.describe(e).splitlines()) == 3 + ed.MAX_FRAMES


@pytest.fixture
def page(app):
    p = Page()
    yield p
    p.deleteLater()


def test_page_shows_copy_button_only_for_unexpected_errors(app, page):
    page.show_error("ページの範囲が正しくありません。")
    assert page.copy_button.isHidden()

    app.clipboard().setText("前の中身")
    page.show_error("変換の予定を作れませんでした：" + describe_error(_raised(KeyError(SECRET))))
    assert not page.copy_button.isHidden() and page.copy_button.text() == ed.COPY_LABEL
    assert app.clipboard().text() == "前の中身"   # 押すまでは何も入れない
    page.copy_button.click()
    assert "エラーの種類：KeyError" in app.clipboard().text() and "SECRET" not in app.clipboard().text()
    assert page.copy_button.text() == ed.COPIED_LABEL

    page.show_error(describe_error(_raised(TypeError("x"))))   # 次のエラーでは押す前に戻る
    assert page.copy_button.text() == ed.COPY_LABEL
    page.show_error(describe_error(_raised(ValueError("入力の誤り"))))
    assert page.copy_button.isHidden()
    page.show_error(describe_error(_raised(TypeError("x"))))
    page.clear_messages()
    assert page.copy_button.isHidden()


def test_each_page_copies_its_own_error(app, page):
    """同じ種類のエラーが後から別の画面で出ても、その画面に出ているエラーの詳細をコピーする。"""
    def alpha():
        return {}["x"]

    other = Page()
    try:
        alpha()
    except KeyError as e:
        page.show_error(describe_error(e))
    other.show_error(describe_error(_raised(KeyError("y"))))
    page.copy_button.click()
    assert " alpha" in app.clipboard().text()
    other.deleteLater()


def test_rename_preview_error_has_copy_button(app, tmp_path, monkeypatch):
    """ファイル名変換の予定を作るときの想定外のエラーにも、ボタンが出る。"""
    from ltl_prep.core import rename
    from ltl_prep.gui.main_window import MainWindow

    def broken(*_a):
        return {}["x"]
    win = MainWindow()
    p = win.pages["rename"]
    p.folder.set_path(str(tmp_path))
    monkeypatch.setattr(rename, "build_plan", broken)
    p.text.setPlainText("甲1\t契約書")
    p.refresh_preview()
    assert not p.copy_button.isHidden() and "KeyError" in p.error.text()
    win.deleteLater()


def test_details_of_an_error_in_the_worker(app):
    """別スレッドの処理で起きたエラーも、起きた場所まで分かる。"""
    messages = []
    job = Job(lambda: {}["ない"])
    job.signals.failed.connect(messages.append)
    job.run()
    assert "ltl_prep.gui.worker" in ed.details_for(messages[0]) and "<lambda>" in ed.details_for(messages[0])


def test_error_box_stays_open_after_copy(app, monkeypatch):
    done = []

    def press_copy(box: QMessageBox):
        box.show()
        button = next(b for b in box.buttons() if b.text() == ed.COPY_LABEL)
        button.click()
        done.append((box.isVisible(), button.text(), QApplication.clipboard().text()))
        QTest.keyClick(box, Qt.Key.Key_Escape)
        assert not box.isVisible()   # Esc では閉じる

    monkeypatch.setattr(QMessageBox, "exec", press_copy)
    e = _raised(ValueError(SECRET))
    app_mod._excepthook(type(e), e, e.__traceback__)
    visible, label, copied = done[0]
    assert visible and label == ed.COPIED_LABEL
    assert "エラーの種類：ValueError" in copied and "SECRET" not in copied
