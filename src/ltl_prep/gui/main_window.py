"""メイン画面。左のナビで4つの機能と設定を切り替える。"""

from __future__ import annotations

from PyQt6.QtCore import QSize, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
    QPushButton, QStackedWidget, QWidget,
)

from .. import __version__
from ..credentials import KeyStore
from ..store_license import STORE_PAGE_URL, LicenseState, StoreLicense, message_for
from .settings_store import AppSettings
from .pages.about import AboutPage
from .pages.base import Page
from .pages.redact import RedactPage
from .pages.rename import RenamePage
from .pages.schedule import SchedulePage
from .pages.settings import SettingsPage
from .pages.split import SplitPage
from .pages.stamp import StampPage
from .worker import JobRunner

APP_TITLE = "LTL 書証準備ツール"

# ナビの並び。作業の順（墨消し → 分割 → 番号 → 説明書 → ファイル名）に並べ、設定は区切りの下に置く。
# 墨消しは必要なときだけ使う段階なので 0 番にする。
STEP_PAGES: tuple[tuple[str, type[Page]], ...] = (
    ("redact", RedactPage),
    ("split", SplitPage),
    ("stamp", StampPage),
    ("schedule", SchedulePage),
    ("rename", RenamePage),
)
NAV_LABELS = {
    "redact": "0  墨消し",
    "split": "1  PDF分割",
    "stamp": "2  証拠番号付与",
    "schedule": "3  証拠説明書",
    "rename": "4  ファイル名変換",
    "settings": "設定",
    "about": "このソフトについて",
}


class MainWindow(QMainWindow):
    # Store の結果は Store の作業用スレッドから届くので、シグナルで画面のスレッドに渡す
    license_read = pyqtSignal(object)
    license_changed = pyqtSignal()
    purchase_done = pyqtSignal(str)

    def __init__(self, settings: AppSettings | None = None, keys: KeyStore | None = None,
                 store: StoreLicense | None = None):
        super().__init__()
        # 画面どうしで共有するもの。テストでは差し替える
        self.settings = settings if settings is not None else AppSettings()
        self.keys = keys if keys is not None else KeyStore()
        self.context = {"settings": self.settings, "keys": self.keys}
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
            self._add_page(key, cls(context=self.context))
        self._add_separator()
        self._add_page("settings", SettingsPage(context=self.context))
        self._add_page("about", AboutPage(context=self.context))

        # 段階の受け渡し：ある画面の出力を次の画面の入力にする
        keys = [k for k, _ in STEP_PAGES]
        for here, nxt in zip(keys, keys[1:]):
            self.pages[here].forward_requested.connect(
                lambda folder, extra, nxt=nxt: self.forward(nxt, folder, extra))
        for page in self.pages.values():
            page.open_settings.connect(lambda: self.show_page("settings"))

        self.runner.busy_changed.connect(self._on_busy)
        self.nav.currentRowChanged.connect(self._on_nav)
        self.show_page("split")   # 墨消しは必要なときだけなので、起動時は分割を出す
        self.statusBar().showMessage(f"バージョン {__version__}")
        self._setup_license(store if store is not None else StoreLicense())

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

    def forward(self, key: str, folder: str, schedule_file: str = "") -> None:
        """前の段階の出力を持って、次の画面へ移る。"""
        self.pages[key].accept_input(folder, schedule_file)
        self.show_page(key)

    # --- Store の試用 ---
    def _setup_license(self, store: StoreLicense) -> None:
        self.store = store
        self.license = LicenseState("unknown")
        self._expired_notified = False
        self.license_label = QLabel()
        self.license_label.setObjectName("licenseLabel")
        self.buy_button = QPushButton("購入する")
        self.buy_button.clicked.connect(self.purchase)
        self.statusBar().addPermanentWidget(self.license_label)
        self.statusBar().addPermanentWidget(self.buy_button)
        self.license_label.hide()
        self.buy_button.hide()
        self.license_read.connect(self.apply_license)
        self.license_changed.connect(self.refresh_license)
        self.purchase_done.connect(self._on_purchase_done)
        if store.available:
            store.watch(self.license_changed.emit)
            self.refresh_license()

    def refresh_license(self) -> None:
        self.store.read(self.license_read.emit)

    def apply_license(self, state: LicenseState) -> None:
        """試用の状態を画面に出す。期限切れなら作業できないようにして購入を案内する。"""
        self.license = state
        text = message_for(state)
        self.license_label.setText(text)
        self.license_label.setVisible(bool(text))
        self.buy_button.setVisible(state.kind in ("trial", "expired"))
        locked = not state.usable
        self.nav.setEnabled(not locked)
        self.stack.setEnabled(not locked)
        if locked and not self._expired_notified:
            self._expired_notified = True
            ans = QMessageBox.question(
                self, APP_TITLE,
                "無料の試用期間（30日）が終わりました。\n"
                "続けて使うには、Microsoft Store で購入してください。今すぐ購入の画面を開きますか？")
            if ans == QMessageBox.StandardButton.Yes:
                self.purchase()
        if not locked:
            self._expired_notified = False

    def purchase(self) -> None:
        self.buy_button.setEnabled(False)
        self.store.purchase(int(self.winId()), self.purchase_done.emit)

    def _on_purchase_done(self, result: str) -> None:
        self.buy_button.setEnabled(True)
        if result == "purchased":
            self.refresh_license()
        elif result == "error":
            # 購入の画面を出せなかったときは、Store アプリの商品ページを開く
            QDesktopServices.openUrl(QUrl(STORE_PAGE_URL))

    # --- 処理中の扱い ---
    def _on_busy(self, _busy: bool) -> None:
        # 処理中は、どの画面でも実行ボタンを押せないようにする（同時に1件だけ）
        for page in self.pages.values():
            page.refresh()

    def closeEvent(self, e):  # noqa: N802
        unsaved = [p.unsaved_message() for p in self.pages.values() if p.has_unsaved()]
        if unsaved:
            ans = QMessageBox.question(
                self, APP_TITLE,
                "\n".join(unsaved) + "\n終了すると入力は消えます。終了しますか？")
            if ans != QMessageBox.StandardButton.Yes:
                e.ignore()
                return
        if self.runner.busy:
            ans = QMessageBox.question(
                self, APP_TITLE,
                "処理の途中です。終了すると、書き出し途中のフォルダが残ることがあります。終了しますか？")
            if ans != QMessageBox.StandardButton.Yes:
                e.ignore()
                return
        for page in self.pages.values():
            page.shutdown()
        self.keys.clear_memory()   # 起動中だけ持っていたキー（Bedrock の短期キー等）を消す
        e.accept()
