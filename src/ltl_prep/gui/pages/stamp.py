"""2. 証拠番号付与の画面（中身は次の段階で実装）。"""

from __future__ import annotations

from ..widgets import NoteBox, PathPicker
from .base import Page


class StampPage(Page):
    TITLE = "2. 証拠番号付与"
    LEAD = "フォルダ内の各PDFの1ページ目に「甲第1号証」などの番号を入れます。元のPDFは変更しません。"
    RUN_LABEL = "番号を付ける"
    NEXT_LABEL = "証拠説明書へ進む"

    def build_body(self) -> None:
        self.folder = PathPicker("folder")
        self.folder.changed.connect(lambda _: self.refresh())
        self.body.addWidget(self.folder)
        self.body.addWidget(NoteBox("この画面は準備中です。"))

    def accept_input(self, folder: str) -> None:
        self.folder.set_path(folder)

    def can_run(self) -> bool:
        return False
