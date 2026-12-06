"""メイン画面。左のナビで4つの機能と設定を切り替える。"""

from __future__ import annotations

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import (
    QHBoxLayout, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
    QStackedWidget, QWidget,
)

from .. import __version__
from .pages.base import Page
from .pages.rename import RenamePage
from .pages.schedule import SchedulePage
from .pages.settings import SettingsPage
from .pages.split import SplitPage
from .pages.stamp import StampPage
from .worker import JobRunner

APP_TITLE = "LTL 書証準備ツール"

# ナビの並び。作業の順（分割 → 番号 → 説明書 → ファイル名）に並べ、設定は区切りの下に置く。
STEP_PAGES: tuple[tuple[str, type[Page]], ...] = (
    ("split", SplitPage),
    ("stamp", StampPage),
    ("schedule", SchedulePage),
    ("rename", RenamePage),
)
NAV_LABELS = {
    "split": "1  PDF分割",
    "stamp": "2  証拠番号付与",
    "schedule": "3  証拠説明書",
    "rename": "4  ファイル名変換",
    "settings": "設定",
}


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(980, 680)
        self.setMinimumSize(760, 520)

        self.runner = JobRunner(self)
        self.pages: dict[str, Page] = {}
        self._nav_keys: list[str | None] = []   # ナビの行 → 画面のキー（区切りは None）

        central = QWidget()
        lay = QHBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setFixedWidth(190)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.stack = QStackedWidget()
        lay.addWidget(self.nav)
        lay.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        for key, cls in STEP_PAGES:
            self._add_page(key, cls())
        self._add_separator()
        self._add_page("settings", SettingsPage())

        # 段階の受け渡し：ある画面の出力を次の画面の入力にする
        keys = [k for k, _ in STEP_PAGES]
        for here, nxt in zip(keys, keys[1:]):
            self.pages[here].forward_requested.connect(
                lambda folder, nxt=nxt: self.forward(nxt, folder))

        self.runner.busy_changed.connect(self._on_busy)
        self.nav.currentRowChanged.connect(self._on_nav)
        self.nav.setCurrentRow(0)
        self.statusBar().showMessage(f"バージョン {__version__}")

    # --- 構築 ---
    def _add_page(self, key: str, page: Page) -> None:
        page.runner = self.runner
        page.status_message.connect(lambda msg: self.statusBar().showMessage(msg))
        self.pages[key] = page
        self.stack.addWidget(page)
        QListWidgetItem(NAV_LABELS[key], self.nav)
        self._nav_keys.append(key)

    def _add_separator(self) -> None:
        item = QListWidgetItem("", self.nav)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        item.setSizeHint(QSize(0, 14))
        self._nav_keys.append(None)

    # --- 切り替え ---
    def _on_nav(self, row: int) -> None:
        key = self._nav_keys[row] if 0 <= row < len(self._nav_keys) else None
        if key is not None:
            self.stack.setCurrentWidget(self.pages[key])

    def show_page(self, key: str) -> None:
        self.nav.setCurrentRow(self._nav_keys.index(key))

    def current_key(self) -> str:
        w = self.stack.currentWidget()
        return next(k for k, p in self.pages.items() if p is w)

    def forward(self, key: str, folder: str) -> None:
        """前の段階の出力フォルダを持って、次の画面へ移る。"""
        self.pages[key].accept_input(folder)
        self.show_page(key)

    # --- 処理中の扱い ---
    def _on_busy(self, _busy: bool) -> None:
        # 処理中は、どの画面でも実行ボタンを押せないようにする（同時に1件だけ）
        for page in self.pages.values():
            page.refresh()

    def closeEvent(self, e):  # noqa: N802
        if self.runner.busy:
            ans = QMessageBox.question(
                self, APP_TITLE,
                "処理の途中です。終了すると、書き出し途中のフォルダが残ることがあります。終了しますか？")
            if ans != QMessageBox.StandardButton.Yes:
                e.ignore()
                return
        for page in self.pages.values():
            page.shutdown()
        e.accept()
