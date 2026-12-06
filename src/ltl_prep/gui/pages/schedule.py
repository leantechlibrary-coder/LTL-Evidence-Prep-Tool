"""3. 証拠説明書作成支援の画面（中身は次の段階で実装）。"""

from __future__ import annotations

from ..widgets import NoteBox, PathPicker
from .base import Page


class SchedulePage(Page):
    TITLE = "3. 証拠説明書"
    LEAD = ("番号付きのPDFから証拠説明書（Excel）の下書きを作ります。"
            "AIに1ページ目を読ませて標目などを埋めることも、手入力で作ることもできます。")
    RUN_LABEL = "証拠説明書を作る"
    NEXT_LABEL = "ファイル名変換へ進む"

    def build_body(self) -> None:
        self.folder = PathPicker("folder")
        self.folder.changed.connect(lambda _: self.refresh())
        self.body.addWidget(self.folder)
        self.body.addWidget(NoteBox("この画面は準備中です。"))

    def accept_input(self, folder: str) -> None:
        self.folder.set_path(folder)

    def can_run(self) -> bool:
        return False
