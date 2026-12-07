"""PDFページの縮小表示の一覧。

縮小画像は別スレッドで1ページずつ描き、描けたものから一覧に入れる。
PDFを選び直したら、前の描画は途中でやめる。
"""

from __future__ import annotations

import threading

from PyQt6.QtCore import QRect, QSize, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView, QListView, QListWidget, QListWidgetItem, QStyle,
    QStyledItemDelegate,
)

from ..core.split import iter_thumbnails
from . import theme

RENDER_WIDTH = 260          # 描く幅（画素）。表示はこれ以下に縮めて使う
CAPTION_HEIGHT = 40         # 画像の下の文字欄
ROLE_PAGE = Qt.ItemDataRole.UserRole + 1
ROLE_ASPECT = Qt.ItemDataRole.UserRole + 2   # 高さ/幅


class ThumbnailLoader(QThread):
    """縮小画像を1ページずつ描いて渡す。"""

    page_ready = pyqtSignal(int, QImage)
    failed = pyqtSignal(str)

    def __init__(self, path: str, width: int = RENDER_WIDTH, parent=None):
        super().__init__(parent)
        self.path, self.width = path, width
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        try:
            for i, w, h, stride, data in iter_thumbnails(self.path, self.width, self._stop.is_set):
                img = QImage(data, w, h, stride, QImage.Format.Format_RGB888).copy()
                self.page_ready.emit(i, img)
        except Exception:  # noqa: BLE001 — 途中で読めなくなったPDF
            if not self._stop.is_set():
                self.failed.emit("ページの表示中にPDFを読めなくなりました。")


class _PageDelegate(QStyledItemDelegate):
    """1ページ分の枠を描く。区切り（新しいファイルの先頭）は青い太枠にする。

    区切りの候補（まだ確定していないもの）は、注意書きの黄色の点線枠と「候補（高）」の文字で示す。
    """

    def __init__(self, grid: "PageGrid"):
        super().__init__(grid)
        self.grid = grid

    def sizeHint(self, option, index):  # noqa: N802
        return self.grid.cell_size()

    def paint(self, p: QPainter, option, index):
        grid = self.grid
        page = index.data(ROLE_PAGE)
        is_start = grid.is_file_start(page)
        marked = page in grid.marks
        cand = grid.candidates.get(page)
        r = option.rect.adjusted(4, 4, -4, -4)

        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if marked:
            bg = QColor(theme.SELECTED_ROW)
        elif cand is not None:
            bg = QColor(theme.NOTE_BG)   # 候補は注意書きと同じ薄い黄色（文字でも「候補」と出す）
        else:
            bg = QColor(theme.PANEL)
        p.fillRect(r, bg)

        # 画像
        img_area = QRect(r.left() + 8, r.top() + 8, r.width() - 16, r.height() - 16 - CAPTION_HEIGHT)
        pm: QPixmap | None = index.data(Qt.ItemDataRole.DecorationRole)
        aspect = index.data(ROLE_ASPECT) or 1.414
        w = img_area.width()
        h = int(w * aspect)
        if h > img_area.height():
            h = img_area.height()
            w = int(h / aspect)
        target = QRect(img_area.left() + (img_area.width() - w) // 2, img_area.top(), w, h)
        if pm is not None and not pm.isNull():
            p.drawPixmap(target, pm)
        else:
            p.fillRect(target, QColor(theme.BG))   # 描画待ち
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.drawRect(target)

        # 文字欄：ページ番号と、ファイルの先頭ならその番号
        cap = QRect(r.left(), r.bottom() - CAPTION_HEIGHT, r.width(), CAPTION_HEIGHT)
        f = QFont(p.font())
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(theme.TEXT))
        top = QRect(cap.left(), cap.top(), cap.width(), CAPTION_HEIGHT // 2)
        p.drawText(top, Qt.AlignmentFlag.AlignCenter, f"{page + 1}")
        if is_start:
            f.setBold(False)
            p.setFont(f)
            p.setPen(QColor(theme.TEXT if marked else theme.SUBTEXT))
            bottom = QRect(cap.left(), cap.top() + CAPTION_HEIGHT // 2, cap.width(), CAPTION_HEIGHT // 2)
            p.drawText(bottom, Qt.AlignmentFlag.AlignCenter, f"ファイル{grid.file_number(page)}の先頭")
        elif cand is not None:
            f.setBold(False)
            p.setFont(f)
            p.setPen(QColor(theme.TEXT))
            bottom = QRect(cap.left(), cap.top() + CAPTION_HEIGHT // 2, cap.width(), CAPTION_HEIGHT // 2)
            p.drawText(bottom, Qt.AlignmentFlag.AlignCenter, f"候補（{cand.level}）")

        # 枠
        if marked:
            p.setPen(QPen(QColor(theme.NAV_SELECTED), 4))
            p.drawRect(r.adjusted(2, 2, -2, -2))
        elif cand is not None:
            # 確信度が高いほど太く（高 4px・中 3px・低 2px）。色は注意書きの枠の色だけを使う
            width = {"高": 4, "中": 3}.get(cand.level, 2)
            p.setPen(QPen(QColor(theme.NOTE_BORDER), width, Qt.PenStyle.DashLine))
            p.drawRect(r.adjusted(2, 2, -2, -2))
        else:
            p.setPen(QPen(QColor(theme.BORDER), 1))
            p.drawRect(r)
        if option.state & QStyle.StateFlag.State_HasFocus and grid.hasFocus():
            p.setPen(QPen(QColor(theme.TEXT), 1, Qt.PenStyle.DotLine))
            p.drawRect(r.adjusted(6, 6, -6, -6))
        p.restore()


class PageGrid(QListWidget):
    """ページを並べ、クリック（またはスペースキー）で区切りを付け外しする一覧。

    marks: 新しいファイルの先頭にするページ（0始まり）。1ページ目は常に先頭なので含めない。
    """

    marks_changed = pyqtSignal()
    load_failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setUniformItemSizes(True)
        self.setSpacing(4)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setItemDelegate(_PageDelegate(self))
        self.marks: set[int] = set()
        self.candidates: dict = {}   # ページ（0始まり）→ core.split_hints.SplitCandidate
        self._thumb_width = 160
        self._loader: ThumbnailLoader | None = None
        self.itemClicked.connect(lambda it: self.toggle(it.data(ROLE_PAGE)))

    # --- 大きさ ---
    def cell_size(self) -> QSize:
        w = self._thumb_width + 24
        return QSize(w, int(self._thumb_width * 1.414) + 24 + CAPTION_HEIGHT)

    def set_thumb_width(self, width: int) -> None:
        self._thumb_width = max(80, min(int(width), RENDER_WIDTH))
        self.setGridSize(self.cell_size())
        self.doItemsLayout()

    # --- 読み込み ---
    def load(self, path: str, sizes: list[tuple[float, float]]) -> None:
        """ページの枠を先に並べ、縮小画像は別スレッドで描いて順に入れる。"""
        self.stop_loading()
        self.clear()
        self.marks.clear()
        self.candidates = {}
        for i, (w, h) in enumerate(sizes):
            it = QListWidgetItem()
            it.setData(ROLE_PAGE, i)
            it.setData(ROLE_ASPECT, (h / w) if w > 0 else 1.414)
            it.setToolTip(f"{i + 1}ページ目")
            self.addItem(it)
        self.setGridSize(self.cell_size())
        loader = ThumbnailLoader(path, parent=self)
        loader.page_ready.connect(self._on_page)
        loader.failed.connect(self.load_failed)
        self._loader = loader
        loader.start()
        self.marks_changed.emit()

    def _on_page(self, i: int, img: QImage) -> None:
        if self.sender() is not self._loader:
            return   # 前のPDFの描画の残り
        it = self.item(i)
        if it is not None:
            it.setData(Qt.ItemDataRole.DecorationRole, QPixmap.fromImage(img))

    def stop_loading(self, wait_ms: int = 3000) -> None:
        if self._loader is not None:
            self._loader.stop()
            self._loader.wait(wait_ms)
            self._loader = None

    def is_loading(self) -> bool:
        return self._loader is not None and self._loader.isRunning()

    def unload(self) -> None:
        self.stop_loading()
        self.clear()
        self.marks.clear()
        self.candidates = {}
        self.marks_changed.emit()

    # --- 候補 ---
    def set_candidates(self, candidates) -> None:
        """区切りの候補を表示する。候補は区切りにしない（人が押して確定する）。"""
        self.candidates = {c.page: c for c in candidates if 0 < c.page < self.count()}
        for i in range(self.count()):
            it = self.item(i)
            c = self.candidates.get(i)
            tip = f"{i + 1}ページ目"
            if c is not None:
                tip += f"\n区切りの候補（確信度：{c.level}）\n" + "\n".join(f"・{r}" for r in c.reasons)
            it.setToolTip(tip)
        self.viewport().update()

    def accept_candidates(self, levels=("高",)) -> int:
        """指定した確信度の候補を区切りにする。増えた区切りの数を返す。"""
        add = {p for p, c in self.candidates.items() if c.level in levels} - self.marks
        if add:
            self.marks |= add
            self.viewport().update()
            self.marks_changed.emit()
        return len(add)

    # --- 区切り ---
    def page_count(self) -> int:
        return self.count()

    def is_file_start(self, page: int) -> bool:
        return page == 0 or page in self.marks

    def file_number(self, page: int) -> int:
        """そのページが何番目のファイルに入るか（1始まり）。"""
        return 1 + sum(1 for m in self.marks if m <= page)

    def toggle(self, page: int) -> None:
        if page is None or page <= 0 or page >= self.count():
            return   # 1ページ目は常にファイルの先頭
        if page in self.marks:
            self.marks.discard(page)
        else:
            self.marks.add(page)
        self.viewport().update()
        self.marks_changed.emit()

    def clear_marks(self) -> None:
        if self.marks:
            self.marks.clear()
            self.viewport().update()
            self.marks_changed.emit()

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            it = self.currentItem()
            if it is not None:
                self.toggle(it.data(ROLE_PAGE))
                return
        super().keyPressEvent(e)
