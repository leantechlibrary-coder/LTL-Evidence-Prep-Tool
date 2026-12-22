"""アプリの起動。

起動時にネットワークへは接続しない（design.md §5.5）。
"""

from __future__ import annotations

import sys

from PyQt6.QtGui import QFont, QFontDatabase
from PyQt6.QtWidgets import QApplication, QMessageBox

from . import error_details, theme
from .main_window import APP_TITLE, MainWindow


def _pick_font() -> QFont:
    """OS に入っている日本語UIフォントを選ぶ。なければ Qt の既定のまま。"""
    families = set(QFontDatabase.families())
    for name in theme.FONT_FAMILIES:
        if name in families:
            return QFont(name, theme.FONT_POINT_SIZE)
    f = QApplication.font()
    f.setPointSize(theme.FONT_POINT_SIZE)
    return f


_in_hook = False


def _error_box(exc: BaseException) -> QMessageBox:
    """想定外のエラーのお知らせ。「詳細をコピー」を押しても閉じない。"""
    text = error_details.unexpected_text(exc)
    box = QMessageBox(QMessageBox.Icon.Warning, APP_TITLE,
                      f"{text}。\n直前の操作は完了していない可能性があります。入力した内容は残っています。",
                      QMessageBox.StandardButton.Ok)
    box.setEscapeButton(QMessageBox.StandardButton.Ok)   # ボタンが2つでも、Esc と窓の×で閉じられるように
    details = error_details.details_for(text)
    button = box.addButton(error_details.COPY_LABEL, QMessageBox.ButtonRole.ActionRole)
    button.setToolTip(error_details.COPY_TIP)
    button.clicked.disconnect()   # 押すと閉じる、という元の動きを外す
    button.clicked.connect(lambda: error_details.copy(details, button))
    return box


def _excepthook(exc_type, exc, tb) -> None:
    """画面側の処理で想定外の例外が出ても、アプリを止めずに知らせる。

    PyQt6 は sys.excepthook が既定のままだと、スロットの中の例外でプロセスを止める
    （表に入力した内容が消える）。中身（パスなど）は出さず、種類だけを見せる。
    """
    global _in_hook
    sys.__excepthook__(exc_type, exc, tb)
    if _in_hook or issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
        return
    _in_hook = True
    try:
        if QApplication.instance() is not None:
            _error_box(exc.with_traceback(tb)).exec()
    except Exception:  # noqa: BLE001 — 知らせる処理で落ちないように
        pass
    finally:
        _in_hook = False


def install_excepthook() -> None:
    sys.excepthook = _excepthook


def create_app(argv: list[str] | None = None) -> QApplication:
    app = QApplication.instance() or QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(APP_TITLE)
    app.setOrganizationName("Lean Tech Library")
    app.setStyle("Fusion")   # OSの見た目の差を減らし、スタイルシートを確実に効かせる
    app.setFont(_pick_font())
    app.setStyleSheet(theme.stylesheet())
    return app


def main() -> int:
    app = create_app()
    install_excepthook()
    win = MainWindow()
    win.show()
    return app.exec()
