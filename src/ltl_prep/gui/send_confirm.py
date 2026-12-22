"""AIに送る前の確認の窓。"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QVBoxLayout,
)

from ..ai import providers
from ..core import split
from .widgets import NoteBox, rgb_image, sub_label

_ROLE_PATH = Qt.ItemDataRole.UserRole + 1


class SendConfirmDialog(QDialog):
    """AIに送る前の確認。送り先・モデル・送るファイルの一覧と、選んだファイルの1ページ目を見せる。"""

    def __init__(self, parent, provider: str, model: str, rows: list[tuple[str, str]],
                 with_ocr_text: bool = False):
        super().__init__(parent)
        self.setWindowTitle("AIに送る内容の確認")
        self.resize(760, 520)
        lay = QVBoxLayout(self)
        name = providers.DISPLAY_NAMES[provider]
        if providers.is_local(provider):
            app = "Ollama" if provider == providers.OLLAMA else "LM Studio"
            head = f"このPCの {app}（{model}）で、次の{len(rows)}件の1ページ目を読み取ります。PCの外には送りません。"
        else:
            head = f"{name}（{model}）に、次の{len(rows)}件の1ページ目の画像を送ります。2ページ目以降は送りません。"
        if with_ocr_text:
            head += ("\nこのPCで読み取った1ページ目の文字（最大2,000文字）も添えます"
                     + ("。" if providers.is_local(provider) else "（設定で選んだため）。"))
        lay.addWidget(NoteBox(head))

        mid = QHBoxLayout()
        self.list = QListWidget()
        for label, path in rows:
            it = QListWidgetItem(f"{label or '（号証なし）'}　{Path(path).name}　— 1ページ目")
            it.setData(_ROLE_PATH, path)
            self.list.addItem(it)
        self.list.currentItemChanged.connect(self._show)
        mid.addWidget(self.list, 1)
        self.preview = QLabel()
        self.preview.setObjectName("preview")
        self.preview.setFixedSize(260, 360)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mid.addWidget(self.preview)
        lay.addLayout(mid, 1)
        lay.addWidget(sub_label("一覧で選んだファイルの、送る画像（1ページ目）を右に表示しています。"))

        btns = QDialogButtonBox()
        self.send_button = btns.addButton("読み取る" if providers.is_local(provider) else "送信する",
                                          QDialogButtonBox.ButtonRole.AcceptRole)
        self.send_button.setObjectName("primary")
        btns.addButton("やめる", QDialogButtonBox.ButtonRole.RejectRole)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)
        if self.list.count():
            self.list.setCurrentRow(0)

    def _show(self, it, _prev=None) -> None:
        if it is None:
            return
        path = it.data(_ROLE_PATH)
        gen = split.iter_thumbnails(path, 250)
        try:
            _i, w, h, stride, data = next(gen)
        except Exception:  # noqa: BLE001
            self.preview.setText("このPDFは表示できません\n（送らずに失敗として扱います）")
            return
        finally:
            gen.close()
        pm = QPixmap.fromImage(rgb_image(w, h, stride, data))
        self.preview.setPixmap(pm.scaled(250, 350, Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation))
