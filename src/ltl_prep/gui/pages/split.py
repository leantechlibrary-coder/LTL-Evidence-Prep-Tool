"""1. PDF分割の画面。

縮小表示を並べ、新しいファイルの先頭にしたいページをクリックして区切る。
分け方（何ファイル・何ページずつ）は常に画面に出しておき、確認ダイアログは出さない
（元のPDFは変更せず、出力は毎回新しいフォルダなので、やり直しがきく）。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSlider

from ...core import split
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
            "枝番を付ける証拠は、枝番ごとに分けてください。"))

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

    # --- 入力 ---
    def _on_source_changed(self, path: str) -> None:
        self.clear_messages()
        if not path:
            self.grid.unload()
            return
        try:
            sizes = split.inspect_pdf(path)
        except ValueError as exc:
            self.grid.unload()
            self.show_error(str(exc))
            return
        self.grid.load(path, sizes)
        self.status_message.emit(f"{len(sizes)}ページのPDFを開きました。")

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
        self.grid.stop_loading()
