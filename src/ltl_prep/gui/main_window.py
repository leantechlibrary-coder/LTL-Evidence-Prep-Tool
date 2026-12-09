"""メイン画面。左のナビで機能と設定を切り替える。

起点は証拠番号付与（証拠一覧）。分割と墨消しはナビに常には出さず、一覧の1件から開いている間だけ、
一覧の下に字下げして出す（寄り道）。ナビには番号を振らない（Opuさん決定 2026-12-09）。
"""

from __future__ import annotations

from PyQt6.QtCore import QSize, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
    QPushButton, QStackedWidget, QWidget,
)

from .. import __version__
from ..core.evidence_set import EvidenceSet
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

# ナビの並び。作業の順（番号付与 → 説明書 → ファイル名）に並べ、設定は区切りの下に置く。
# 分割・墨消しは番号付与の一覧からの寄り道なので、開いている間だけ番号付与の下に出す。
STEP_PAGES: tuple[tuple[str, type[Page]], ...] = (
    ("stamp", StampPage),
    ("split", SplitPage),
    ("redact", RedactPage),
    ("schedule", SchedulePage),
    ("rename", RenamePage),
)
DETOURS = ("split", "redact")
FORWARD = (("stamp", "schedule"), ("schedule", "rename"))
NAV_LABELS = {
    "stamp": "証拠番号付与",
    "split": "    └ PDF分割",
    "redact": "    └ 墨消し",
    "schedule": "証拠説明書",
    "rename": "ファイル名変換",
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
        self.evidence = EvidenceSet()   # 証拠一覧。起動中だけ持つ（保存しない）
        self.context = {"settings": self.settings, "keys": self.keys, "evidence": self.evidence}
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

        # 段階の受け渡し：番号付与から先だけ、ある画面の出力を次の画面の入力にする
        for here, nxt in FORWARD:
            self.pages[here].forward_requested.connect(
                lambda folder, extra, nxt=nxt: self.forward(nxt, folder, extra))
        for page in self.pages.values():
            page.open_settings.connect(lambda: self.show_page("settings"))
        # 寄り道：一覧の1件から分割・墨消しを開き、終わったら一覧へ戻る
        self.pages["stamp"].open_detour.connect(self.open_detour)
        self.pages["stamp"].lock_changed.connect(self._on_lock_changed)
        for key in DETOURS:
            self.pages[key].detour_finished.connect(self._detour_finished)
        self.evidence.on_change(self._update_detour_nav)
        self._update_detour_nav()

        self.runner.busy_changed.connect(self._on_busy)
        self.nav.currentRowChanged.connect(self._on_nav)
        self.show_page("stamp")   # 起点は証拠番号付与（分割しない人が最初の画面で迷わない）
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

    # --- 寄り道（分割・墨消し） ---
    def open_detour(self, kind: str, entry_id: int, group=None) -> None:
        """一覧の1件を、分割か墨消しの画面で開く。描きかけ・前回の作業があれば、そこから続ける。"""
        e = self.evidence.get(entry_id)
        if e is None or self.evidence.locked:
            return
        self._last_detour_id = entry_id
        page = self.pages[kind]
        self._numbers_before = self.pages["stamp"].current_numbers()
        self._detour_ids = set(self.evidence.ids())
        if page.is_busy():
            page.show_error("書き出しが終わるまでお待ちください。")
            self.show_page(kind)
            return
        if kind == "redact":
            boxes = e.draft.boxes if e.draft and e.draft.kind == "redact" else e.redact_boxes
            ok = page.open_entry(e.id, e.origin, boxes, committed=e.redact_boxes)   # 墨消し前のPDFに描き直す
        else:
            if e.draft and e.draft.kind == "split" and e.draft.group == group:
                starts = e.draft.starts
            elif group is not None:
                starts = e.split_from.starts
            else:
                starts = ()
            path = e.split_from.source.current if group is not None else e.current
            ok = page.open_entry(e.id, path, starts, group=group)
        self._update_detour_nav()
        self.show_page(kind)
        if not ok:
            page.close_entry()
            self._update_detour_nav()

    def _detour_finished(self, message: str) -> None:
        stamp = self.pages["stamp"]
        before = getattr(self, "_numbers_before", {})
        self._update_detour_nav()
        self.show_page("stamp")
        if message:
            stamp.show_result(message)
            stamp.note_number_changes(before)
            # 結果の行（分割で増えた件、墨消しした件）を選ぶ
            new = [i for i in self.evidence.ids() if i not in getattr(self, "_detour_ids", set())]
            stamp.select_ids(new or [self._last_detour_id])

    def _update_detour_nav(self) -> None:
        """開いている寄り道だけナビに出す。開いている件が一覧から外されたら、その寄り道は閉じる。"""
        for key in DETOURS:
            page = self.pages[key]
            if page.is_open() and not page.is_busy() and self.evidence.get(page.entry_id) is None:
                page.close_entry()
            row = self._nav_keys.index(key)
            self.nav.item(row).setHidden(not self.pages[key].is_open())

    def _on_lock_changed(self) -> None:
        """番号を付けたら、開いたままの寄り道（描きかけなし）を閉じる。解除はほかの画面に知らせる。"""
        if self.evidence.locked:
            for key in DETOURS:
                if self.pages[key].is_open():
                    self.pages[key].close_entry()
            self._update_detour_nav()
        for key in ("schedule", "rename"):
            self.pages[key].refresh()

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
