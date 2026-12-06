"""画面で共通に使う部品。"""

from __future__ import annotations

import os
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QVBoxLayout, QWidget,
)


def primary_button(text: str) -> QPushButton:
    """実行ボタン（緑）。"""
    b = QPushButton(text)
    b.setObjectName("primary")
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


def sub_label(text: str = "") -> QLabel:
    """補足文字（灰色）。"""
    lb = QLabel(text)
    lb.setProperty("role", "sub")
    lb.setWordWrap(True)
    return lb


def error_label(text: str = "") -> QLabel:
    """エラー文（赤）。文字として表示するだけで、HTMLとしては解釈しない。"""
    lb = QLabel(text)
    lb.setProperty("role", "error")
    lb.setWordWrap(True)
    lb.setTextFormat(Qt.TextFormat.PlainText)
    lb.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lb


class NoteBox(QFrame):
    """注意書き（黄色の枠）。"""

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("note")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        self.label = QLabel(text)
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(self.label)

    def set_text(self, text: str) -> None:
        self.label.setText(text)


def _local_paths(mime) -> list[str]:
    """ドロップされたもののうち、自PC内のパスだけを返す（URL等は受け付けない）。"""
    if not mime.hasUrls():
        return []
    return [u.toLocalFile() for u in mime.urls() if u.isLocalFile() and u.toLocalFile()]


class PathPicker(QWidget):
    """フォルダまたはファイルを選ぶ欄。「参照」ボタンとドラッグ＆ドロップに対応する。

    欄は読み取り専用にし、手入力は受け付けない（存在確認済みのパスだけを持つ）。
    """

    changed = pyqtSignal(str)

    def __init__(self, mode: str = "folder", exts: tuple[str, ...] = (),
                 placeholder: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        if mode not in ("folder", "file"):
            raise ValueError(mode)
        self.mode = mode
        self.exts = tuple(e.lower() for e in exts)
        self.setAcceptDrops(True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit()
        self.edit.setReadOnly(True)
        self.edit.setPlaceholderText(placeholder or (
            "フォルダをここにドラッグ、または「参照」で選択" if mode == "folder"
            else "ファイルをここにドラッグ、または「参照」で選択"))
        self.button = QPushButton("参照…")
        self.button.clicked.connect(self._browse)
        lay.addWidget(self.edit, 1)
        lay.addWidget(self.button)

    # --- 値 ---
    def path(self) -> str:
        return self.edit.text()

    def accepts(self, path: str) -> bool:
        p = Path(path)
        if self.mode == "folder":
            return p.is_dir()
        return p.is_file() and (not self.exts or p.suffix.lower() in self.exts)

    def set_path(self, path: str) -> bool:
        """受け付けられるパスなら設定して True。そうでなければ何もしない。"""
        if not path or not self.accepts(path):
            return False
        path = os.path.normpath(path)
        if path != self.edit.text():
            self.edit.setText(path)
            self.edit.setToolTip(path)
            self.changed.emit(path)
        return True

    def clear(self) -> None:
        if self.edit.text():
            self.edit.clear()
            self.edit.setToolTip("")
            self.changed.emit("")

    # --- 参照 ---
    def _browse(self) -> None:
        start = self.path() or str(Path.home())
        if self.mode == "folder":
            chosen = QFileDialog.getExistingDirectory(self, "フォルダを選択", start)
        else:
            filt = "対応ファイル (" + " ".join("*" + e for e in self.exts) + ")" if self.exts else ""
            chosen, _ = QFileDialog.getOpenFileName(self, "ファイルを選択", start, filt)
        if chosen:
            self.set_path(chosen)

    # --- ドラッグ＆ドロップ ---
    def dragEnterEvent(self, e):  # noqa: N802 (Qt の名前)
        paths = _local_paths(e.mimeData())
        if len(paths) == 1 and self.accepts(paths[0]):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):  # noqa: N802
        paths = _local_paths(e.mimeData())
        if len(paths) == 1 and self.set_path(paths[0]):
            e.acceptProposedAction()
        else:
            e.ignore()
