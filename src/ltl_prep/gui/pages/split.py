"""1. PDF分割の画面（中身は次の段階で実装）。"""

from __future__ import annotations

from ..widgets import NoteBox, PathPicker
from .base import Page


class SplitPage(Page):
    TITLE = "1. PDF分割"
    LEAD = "スキャンした束を、証拠ごとのPDFに分けます。元のPDFは変更せず、新しいフォルダに書き出します。"
    RUN_LABEL = "分割する"
    NEXT_LABEL = "番号付与へ進む"

    def build_body(self) -> None:
        self.source = PathPicker("file", exts=(".pdf",))
        self.source.changed.connect(lambda _: self.refresh())
        self.body.addWidget(self.source)
        self.body.addWidget(NoteBox("この画面は準備中です。"))

    def can_run(self) -> bool:
        return False
