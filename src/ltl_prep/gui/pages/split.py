"""1. PDF分割の画面。

縮小表示を並べ、新しいファイルの先頭にしたいページをクリックして区切る。
分け方（何ファイル・何ページずつ）は常に画面に出しておき、確認ダイアログは出さない
（元のPDFは変更せず、出力は毎回新しいフォルダなので、やり直しがきく）。

区切りの決め方は「手動／ローカル推定／AI推定」から選ぶ。ローカル推定では、PDFを開くと
別スレッドで候補を探し、縮小表示に黄色の点線枠で示す。候補は区切りにはならず、
人がページを押す（または「確信度が高い候補を区切りにする」を押す）と区切りになる。
AI推定は後の段階で足す（今は選べない）。
"""

from __future__ import annotations

import threading

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QStandardItemModel
from PyQt6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QSlider

from ...core import split, split_hints
from ..thumbs import RENDER_WIDTH, PageGrid
from ..widgets import NoteBox, PathPicker, local_paths, sub_label
from ..worker import Job
from .base import Page

MAX_RANGES_SHOWN = 8   # 要約に並べる範囲の数。超えた分は「ほかN件」


def describe_ranges(ranges: list[tuple[int, int]]) -> str:
    """分け方の要約。ranges は0始まり・両端含む。"""
    def one(a: int, b: int) -> str:
        return f"{a + 1}" if a == b else f"{a + 1}〜{b + 1}"
    shown = " / ".join(one(a, b) for a, b in ranges[:MAX_RANGES_SHOWN])
    rest = len(ranges) - MAX_RANGES_SHOWN
    if rest > 0:
        shown += f" …ほか{rest}件"
    return f"{len(ranges)}個のファイルに分けます：{shown}（ページ）"


MODE_MANUAL, MODE_LOCAL, MODE_AI = "manual", "local", "ai"
MODES = (
    (MODE_MANUAL, "手動"),
    (MODE_LOCAL, "ローカル推定（AIなし・PCの中だけ）"),
    (MODE_AI, "AI推定（準備中）"),
)


def describe_estimate(est: split_hints.SplitEstimate) -> str:
    """候補の要約。"""
    if not est.candidates:
        text = "区切りの候補は見つかりませんでした。"
    else:
        counts = {lv: sum(1 for c in est.candidates if c.level == lv)
                  for lv in (split_hints.HIGH, split_hints.MID, split_hints.LOW)}
        detail = "・".join(f"{lv}{n}" for lv, n in counts.items() if n)
        text = f"区切りの候補が{len(est.candidates)}件あります（確信度 {detail}）。候補のページを押すと区切りになります。"
    n_img = len(est.image_only_pages)
    n_ocr = len(est.ocr_pages)
    if n_ocr:
        text += f"\nテキスト層のない{n_ocr}ページは、上部をPCの中でOCRして判断しました。"
    elif n_img:
        text += f"\n文字の読めないページ（画像だけ）が{n_img}ページあります。そこは白紙と用紙の変化だけで判断しています。"
    if est.truncated:
        text += "\n途中までしか調べていません。"
    return text


class HintLoader(QThread):
    """区切りの候補を別スレッドで探す。"""

    done = pyqtSignal(object)    # split_hints.SplitEstimate
    failed = pyqtSignal(str)
    progress = pyqtSignal(int, int)   # 調べたページ数, 全ページ数

    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self.path = path
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        try:
            est = split_hints.estimate_split_points(self.path, self._stop.is_set,
                                                    progress=self.progress.emit)
        except ValueError as exc:
            if not self._stop.is_set():
                self.failed.emit(str(exc))
            return
        except Exception:  # noqa: BLE001 — 想定外の失敗は中身を出さない
            if not self._stop.is_set():
                self.failed.emit("区切りの候補を探せませんでした。")
            return
        if not self._stop.is_set():
            self.done.emit(est)


class SplitPage(Page):
    TITLE = "1. PDF分割"
    LEAD = "スキャンした束を、証拠ごとのPDFに分けます。元のPDFは変更せず、新しいフォルダに書き出します。"
    RUN_LABEL = "分割する"
    NEXT_LABEL = "番号付与へ進む"
    BODY_EXPANDS = True

    def build_body(self) -> None:
        self.setAcceptDrops(True)

        self.source = PathPicker("file", exts=(".pdf",))
        self.source.changed.connect(self._on_source_changed)
        self.body.addWidget(self.source)

        self.body.addWidget(NoteBox(
            "新しいファイルの先頭にしたいページをクリックすると、そこで区切ります（もう一度クリックで解除）。\n"
            "黄色の点線枠は区切りの候補です。押すまでは区切りになりません。\n"
            "枝番を付ける証拠は、枝番ごとに分けてください。"))

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("区切りの決め方"))
        self.mode = QComboBox()
        self.mode.setAccessibleName("区切りの決め方")
        for key, label in MODES:
            self.mode.addItem(label, key)
        ai_item = self.mode.model().item(self.mode.findData(MODE_AI)) \
            if isinstance(self.mode.model(), QStandardItemModel) else None
        if ai_item is not None:
            ai_item.setEnabled(False)   # AI推定は後の段階で足す
        self.mode.setCurrentIndex(self.mode.findData(MODE_LOCAL))
        self.mode.currentIndexChanged.connect(self._on_mode_changed)
        mode_row.addWidget(self.mode)
        self.accept_high_button = QPushButton("確信度が高い候補を区切りにする")
        self.accept_high_button.clicked.connect(self._accept_high)
        mode_row.addWidget(self.accept_high_button)
        mode_row.addStretch(1)
        self.body.addLayout(mode_row)
        self.hint_label = sub_label()
        self.hint_label.setTextFormat(Qt.TextFormat.PlainText)
        self.body.addWidget(self.hint_label)
        self._hints: HintLoader | None = None
        self._estimate: split_hints.SplitEstimate | None = None

        row = QHBoxLayout()
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(self.summary, 1)
        row.addWidget(sub_label("表示の大きさ"))
        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(80, RENDER_WIDTH)
        self.size_slider.setValue(160)
        self.size_slider.setFixedWidth(140)
        self.size_slider.setAccessibleName("縮小表示の大きさ")
        row.addWidget(self.size_slider)
        self.clear_button = QPushButton("区切りをすべて解除")
        self.clear_button.clicked.connect(lambda: self.grid.clear_marks())
        row.addWidget(self.clear_button)
        self.body.addLayout(row)

        self.grid = PageGrid()
        self.grid.setAcceptDrops(False)   # ドロップは画面全体で受ける
        self.grid.viewport().setAcceptDrops(False)
        self.grid.marks_changed.connect(self._on_marks_changed)
        self.grid.load_failed.connect(self.show_error)
        self.size_slider.valueChanged.connect(self.grid.set_thumb_width)
        self.grid.set_thumb_width(self.size_slider.value())
        self.body.addWidget(self.grid, 1)

        self._on_marks_changed()
        self._update_hint_ui()

    # --- 入力 ---
    def _on_source_changed(self, path: str) -> None:
        self.clear_messages()
        self._stop_hints()
        self._estimate = None
        if not path:
            self.grid.unload()
            self._update_hint_ui()
            return
        try:
            sizes = split.inspect_pdf(path)
        except ValueError as exc:
            self.grid.unload()
            self.show_error(str(exc))
            self._update_hint_ui()
            return
        self.grid.load(path, sizes)
        self.status_message.emit(f"{len(sizes)}ページのPDFを開きました。")
        if self.current_mode() == MODE_LOCAL:
            self._start_hints()
        self._update_hint_ui()

    # --- 区切りの候補 ---
    def current_mode(self) -> str:
        return self.mode.currentData() or MODE_MANUAL

    def _on_mode_changed(self) -> None:
        if self.current_mode() == MODE_LOCAL:
            if self._estimate is None and self.grid.page_count() > 0 and not self.hints_running():
                self._start_hints()
        else:
            self._stop_hints()
        self._show_candidates()
        self._update_hint_ui()

    def _start_hints(self) -> None:
        self._stop_hints()
        loader = HintLoader(self.source.path(), parent=self)
        loader.done.connect(self._on_hints_done)
        loader.failed.connect(self._on_hints_failed)
        loader.finished.connect(self._update_hint_ui)
        loader.progress.connect(self._on_hints_progress)
        self._hints = loader
        loader.start()

    def _stop_hints(self, wait_ms: int = 3000) -> None:
        if self._hints is not None:
            self._hints.stop()
            self._hints.wait(wait_ms)
            self._hints = None

    def hints_running(self) -> bool:
        return self._hints is not None and self._hints.isRunning()

    def _on_hints_done(self, est) -> None:
        if self.sender() is not self._hints:
            return   # 前のPDFの結果
        self._estimate = est
        self._show_candidates()
        self._update_hint_ui()

    def _on_hints_progress(self, done: int, total: int) -> None:
        if self.sender() is self._hints and total > 0:
            self.hint_label.setText(f"区切りの候補を探しています…　{done}/{total}ページ（PCの中だけで調べます）")

    def _on_hints_failed(self, message: str) -> None:
        if self.sender() is not self._hints:
            return
        self.hint_label.setText(message)

    def _show_candidates(self) -> None:
        if self.current_mode() == MODE_LOCAL and self._estimate is not None:
            self.grid.set_candidates(self._estimate.candidates)
        else:
            self.grid.set_candidates([])

    def _accept_high(self) -> None:
        n = self.grid.accept_candidates((split_hints.HIGH,))
        self.status_message.emit(f"確信度が高い候補{n}件を区切りにしました。" if n else "区切りにする候補はありません。")

    def _update_hint_ui(self) -> None:
        local = self.current_mode() == MODE_LOCAL
        has_high = any(c.level == split_hints.HIGH and c.page not in self.grid.marks
                       for c in self.grid.candidates.values())
        self.accept_high_button.setVisible(local)
        self.accept_high_button.setEnabled(local and has_high)
        if not local or self.grid.page_count() == 0:
            self.hint_label.setText("")
            self.hint_label.setVisible(False)
            return
        self.hint_label.setVisible(True)
        if self.hints_running():
            self.hint_label.setText("区切りの候補を探しています…（PCの中だけで調べます）")
        elif self._estimate is not None:
            self.hint_label.setText(describe_estimate(self._estimate))

    def dragEnterEvent(self, e):  # noqa: N802
        paths = local_paths(e.mimeData())
        if len(paths) == 1 and self.source.accepts(paths[0]):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):  # noqa: N802
        paths = local_paths(e.mimeData())
        if len(paths) == 1 and self.source.set_path(paths[0]):
            e.acceptProposedAction()
        else:
            e.ignore()

    def accept_input(self, folder: str, schedule_file: str = "") -> None:
        """墨消しの出力（PDFファイル）を受け取る。"""
        self.source.set_path(folder)

    # --- 区切り ---
    def current_ranges(self) -> list[tuple[int, int]]:
        n = self.grid.page_count()
        if n < 1:
            return []
        return split.compute_ranges(n, sorted(self.grid.marks))

    def _on_marks_changed(self) -> None:
        n = self.grid.page_count()
        self.clear_button.setEnabled(bool(self.grid.marks))
        if n == 0:
            self.summary.setText("")
        elif not self.grid.marks:
            self.summary.setText(f"全{n}ページ。まだ区切りがありません。")
        else:
            self.summary.setText(describe_ranges(self.current_ranges()))
        if hasattr(self, "accept_high_button"):
            self._update_hint_ui()
        self.refresh()

    # --- 実行 ---
    def can_run(self) -> bool:
        return bool(self.source.path()) and self.grid.page_count() > 0 and bool(self.grid.marks)

    def run(self) -> None:
        self.start_job(Job(split.split_pdf, self.source.path(), sorted(self.grid.marks)), self._done)

    def _done(self, result: split.SplitResult) -> None:
        self.show_result(f"{len(result.files)}個のファイルに分けました。出力先：{result.output_dir}",
                         result.output_dir)

    def shutdown(self) -> None:
        self._stop_hints()
        self.grid.stop_loading()
