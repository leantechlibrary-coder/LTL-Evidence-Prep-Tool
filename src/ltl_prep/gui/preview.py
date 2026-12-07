"""PDFのプレビュー欄（証拠説明書の画面で、手入力しながら証拠を見るため）。

選んだ行のPDFを1ページずつ表示する。ページ送り・拡大縮小ができ、「PDFを開く」でいつもの
PDFビューアでも開ける。表示はPC内で描くだけで、どこにも送らない。PDFは読むだけで変更しない。
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices, QImage, QPixmap
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QToolButton, QVBoxLayout, QWidget,
)

from ..core import split
from .widgets import sub_label

ZOOMS = (1.0, 1.5, 2.0, 3.0)   # 欄の幅に対する倍率。1.0 は幅に合わせる（既定）
MIN_WIDTH = 200
EMPTY_TEXT = "行を選ぶと\nそのPDFを表示します"


class PdfPreview(QFrame):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._path = ""
        self._page = 0
        self._count = 0
        self._zoom = 0
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(150)
        self._resize_timer.timeout.connect(lambda: self.show_page(self._page))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)

        nav = QHBoxLayout()
        self.prev_button = QToolButton()
        self.prev_button.setText("◀")
        self.prev_button.setToolTip("前のページ")
        self.prev_button.clicked.connect(lambda: self.show_page(self._page - 1))
        nav.addWidget(self.prev_button)
        self.page_label = QLabel()
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        nav.addWidget(self.page_label, 1)
        self.next_button = QToolButton()
        self.next_button.setText("▶")
        self.next_button.setToolTip("次のページ")
        self.next_button.clicked.connect(lambda: self.show_page(self._page + 1))
        nav.addWidget(self.next_button)
        self.zoom_out_button = QToolButton()
        self.zoom_out_button.setText("－")
        self.zoom_out_button.setToolTip("縮小")
        self.zoom_out_button.clicked.connect(lambda: self.set_zoom(self._zoom - 1))
        nav.addWidget(self.zoom_out_button)
        self.zoom_in_button = QToolButton()
        self.zoom_in_button.setText("＋")
        self.zoom_in_button.setToolTip("拡大")
        self.zoom_in_button.clicked.connect(lambda: self.set_zoom(self._zoom + 1))
        nav.addWidget(self.zoom_in_button)
        lay.addLayout(nav)

        self.image = QLabel(EMPTY_TEXT)
        self.image.setObjectName("preview")
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scroll = QScrollArea()
        self.scroll.setWidget(self.image)
        self.scroll.setWidgetResizable(True)
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.scroll, 1)

        bottom = QHBoxLayout()
        self.caption = sub_label()
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        bottom.addWidget(self.caption, 1)
        self.open_button = QPushButton("PDFを開く")
        self.open_button.setToolTip("いつものPDFビューアで開きます（このアプリはPDFを変更しません）")
        self.open_button.clicked.connect(self.open_external)
        bottom.addWidget(self.open_button)
        lay.addLayout(bottom)

        self.setMinimumWidth(MIN_WIDTH + 40)
        self._update_controls()

    # --- 外から使うもの ---
    def path(self) -> str:
        return self._path

    def page(self) -> int:
        return self._page

    def page_count(self) -> int:
        return self._count

    def set_pdf(self, path: str) -> None:
        """表示するPDFを変える（同じPDFならページを保つ）。空文字で消す。"""
        if path == self._path:
            return
        self._path = path or ""
        self._page = 0
        self._count = 0
        self.caption.setText(Path(path).name if path else "")
        self.show_page(0)

    def set_zoom(self, level: int) -> None:
        level = max(0, min(level, len(ZOOMS) - 1))
        if level != self._zoom:
            self._zoom = level
            self.show_page(self._page)

    def show_page(self, index: int) -> None:
        if not self._path:
            self.image.clear()
            self.image.setText(EMPTY_TEXT)
            self._update_controls()
            return
        if self._count:
            index = max(0, min(index, self._count - 1))
        try:
            dpr = self.devicePixelRatioF() or 1.0
            width = max(MIN_WIDTH, self.scroll.viewport().width() - 24) * ZOOMS[self._zoom]
            count, w, h, stride, data = split.render_page(self._path, index, round(width * dpr))
        except (ValueError, RuntimeError, OSError):
            self._count = 0
            self.image.clear()
            self.image.setText("このPDFは表示できません")
            self._update_controls()
            return
        self._count = count
        self._page = index
        pm = QPixmap.fromImage(QImage(data, w, h, stride, QImage.Format.Format_RGB888).copy())
        pm.setDevicePixelRatio(dpr)
        self.image.setPixmap(pm)
        self._update_controls()

    def open_external(self) -> None:
        """いつものPDFビューアで開く。PDF以外は開かない（実行ファイル等を起動しないため）。"""
        p = Path(self._path) if self._path else None
        if p is None or p.suffix.lower() != ".pdf" or not p.is_file():
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))

    # --- 内部 ---
    def resizeEvent(self, e):  # noqa: N802 — 欄の幅が変わったら描き直す（ドラッグ中は待つ）
        super().resizeEvent(e)
        if self._path:
            self._resize_timer.start()

    def _update_controls(self) -> None:
        has = bool(self._path) and self._count > 0
        self.page_label.setText(f"{self._page + 1} / {self._count}ページ" if has else "")
        self.prev_button.setEnabled(has and self._page > 0)
        self.next_button.setEnabled(has and self._page < self._count - 1)
        self.zoom_out_button.setEnabled(has and self._zoom > 0)
        self.zoom_in_button.setEnabled(has and self._zoom < len(ZOOMS) - 1)
        self.open_button.setEnabled(bool(self._path))
