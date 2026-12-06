"""設定の画面（AIの接続先・モデル・APIキー。中身は証拠説明書の画面と合わせて実装）。"""

from __future__ import annotations

from ..widgets import NoteBox
from .base import Page


class SettingsPage(Page):
    TITLE = "設定"
    LEAD = "証拠説明書の下書きに使うAIの接続先、モデル、APIキーを設定します。"

    def build_body(self) -> None:
        self.body.addWidget(NoteBox("この画面は準備中です。"))
