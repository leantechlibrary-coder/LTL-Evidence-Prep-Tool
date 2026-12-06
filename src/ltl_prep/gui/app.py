"""アプリの起動。

起動時にネットワークへは接続しない（design.md §5.5）。
"""

from __future__ import annotations

import sys

from PyQt6.QtGui import QFont, QFontDatabase
from PyQt6.QtWidgets import QApplication

from . import theme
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
    win = MainWindow()
    win.show()
    return app.exec()
