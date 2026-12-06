"""4. ファイル名変換の画面（中身は次の段階で実装）。"""

from __future__ import annotations

from ...core.rename_input import SUPPORTED_EXTS
from ..widgets import NoteBox, PathPicker, sub_label
from .base import Page


class RenamePage(Page):
    TITLE = "4. ファイル名変換"
    LEAD = ("完成した証拠説明書をもとに、提出用のファイル名にそろえたPDF一式を作ります。"
            "元のフォルダは変更せず、「_提出用」フォルダに書き出します。")
    RUN_LABEL = "提出用に書き出す"

    def build_body(self) -> None:
        self.body.addWidget(sub_label("PDFのフォルダ"))
        self.folder = PathPicker("folder")
        self.folder.changed.connect(lambda _: self.refresh())
        self.body.addWidget(self.folder)
        self.body.addWidget(sub_label("証拠説明書（" + " / ".join(SUPPORTED_EXTS) + "）"))
        self.schedule_file = PathPicker("file", exts=SUPPORTED_EXTS)
        self.schedule_file.changed.connect(lambda _: self.refresh())
        self.body.addWidget(self.schedule_file)
        self.body.addWidget(NoteBox("この画面は準備中です。"))

    def accept_input(self, folder: str, schedule_file: str = "") -> None:
        self.folder.set_path(folder)
        if schedule_file:
            self.schedule_file.set_path(schedule_file)

    def can_run(self) -> bool:
        return False
