"""墨消しの範囲を描くページと、それを拡大・縮小する枠。"""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter, QPen
from PyQt6.QtWidgets import QFrame, QScrollArea, QSizePolicy, QWidget

from . import theme

MARGIN = 8              # ページの周りの余白（画素）
ZOOM_STEPS = (0.25, 0.33, 0.5, 0.67, 0.75, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0, 4.0)
FIT_WIDTH, FIT_PAGE, FIXED = "width", "page", "fixed"
MIN_DRAG_PX = 4         # これより小さいドラッグは範囲にしない（クリックとみなす）


class RedactCanvas(QWidget):
    """1ページを表示し、ドラッグで範囲を描く。範囲はページ上のポイントで持つ。"""

    box_drawn = pyqtSignal(QRectF)
    selection_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(240, 240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setAccessibleName("墨消しするページ")
        self.image: QImage | None = None
        self.page_size = (0.0, 0.0)     # ポイント
        self.boxes: list[QRectF] = []   # ポイント
        self.selected = -1
        self.preview = False            # True なら仕上がり（真っ黒）で描く
        self.scale = 0.0                # 1ポイントあたりの画素。0 ならウィジェットに収まる大きさ
        self._drag_from: QPointF | None = None
        self._drag_to: QPointF | None = None

    # --- 表示の設定 ---
    def set_page(self, image: QImage | None, page_size: tuple[float, float], boxes: list[QRectF]) -> None:
        self.image, self.page_size = image, page_size
        self.set_boxes(boxes)

    def set_boxes(self, boxes: list[QRectF]) -> None:
        self.boxes = list(boxes)
        if self.selected >= len(self.boxes):
            self.selected = -1
        self._drag_from = self._drag_to = None
        self.update()
        self.selection_changed.emit()

    def set_preview(self, on: bool) -> None:
        self.preview = on
        self.update()

    # --- 座標 ---
    def target_rect(self) -> QRectF:
        """ページを描く範囲（縦横比を保って中央に置く）。"""
        pw, ph = self.page_size
        if pw <= 0 or ph <= 0:
            return QRectF()
        area = QRectF(self.rect()).adjusted(MARGIN, MARGIN, -MARGIN, -MARGIN)
        s = self.scale or min(area.width() / pw, area.height() / ph)
        if s <= 0:
            return QRectF()
        w, h = pw * s, ph * s
        return QRectF(area.left() + max(0.0, (area.width() - w) / 2),
                      area.top() + max(0.0, (area.height() - h) / 2), w, h)

    def to_page(self, p: QPointF) -> QPointF:
        t = self.target_rect()
        s = self.page_size[0] / t.width()
        x = min(max(p.x(), t.left()), t.right())
        y = min(max(p.y(), t.top()), t.bottom())
        return QPointF((x - t.left()) * s, (y - t.top()) * s)

    def to_view(self, r: QRectF) -> QRectF:
        t = self.target_rect()
        s = t.width() / self.page_size[0]
        return QRectF(t.left() + r.left() * s, t.top() + r.top() * s, r.width() * s, r.height() * s)

    def box_at(self, p: QPointF) -> int:
        for i in range(len(self.boxes) - 1, -1, -1):   # 上に描いたものから
            if self.to_view(self.boxes[i]).contains(p):
                return i
        return -1

    # --- マウス ---
    def mousePressEvent(self, e):  # noqa: N802
        if e.button() != Qt.MouseButton.LeftButton or self.target_rect().isEmpty():
            return
        self.setFocus()
        p = e.position()
        hit = self.box_at(p)
        if hit >= 0:
            self.selected = hit
            self.update()
            self.selection_changed.emit()
            return
        if not self.target_rect().contains(p):
            return
        self.selected = -1
        self.selection_changed.emit()
        self._drag_from = self._drag_to = p
        self.update()

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._drag_from is not None:
            self._drag_to = e.position()
            self.update()

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self._drag_from is None or e.button() != Qt.MouseButton.LeftButton:
            return
        a, b = self._drag_from, e.position()
        self._drag_from = self._drag_to = None
        self.update()
        if abs(a.x() - b.x()) < MIN_DRAG_PX or abs(a.y() - b.y()) < MIN_DRAG_PX:
            return
        pa, pb = self.to_page(a), self.to_page(b)
        self.box_drawn.emit(QRectF(pa, pb).normalized())

    # --- 描画 ---
    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.BG))
        t = self.target_rect()
        if t.isEmpty():
            p.setPen(QColor(theme.SUBTEXT))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       "証拠番号付与の一覧で証拠を選び、「墨消しする」を押すと、ここにページが出ます。")
            return
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self.image is not None and not self.image.isNull():
            p.drawImage(t, self.image)
        else:
            p.fillRect(t, QColor(theme.PANEL))
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.drawRect(t)

        fill = QColor(0, 0, 0) if self.preview else QColor(0, 0, 0, 170)
        for i, r in enumerate(self.boxes):
            v = self.to_view(r)
            p.fillRect(v, fill)
            if i == self.selected and not self.preview:
                p.setPen(QPen(QColor(theme.NAV_SELECTED), 3))
                p.drawRect(v)
        if self._drag_from is not None and self._drag_to is not None:
            v = QRectF(self._drag_from, self._drag_to).normalized()
            p.fillRect(v, QColor(0, 0, 0, 120))
            p.setPen(QPen(QColor(theme.NAV_SELECTED), 1, Qt.PenStyle.DashLine))
            p.drawRect(v)


class RedactView(QScrollArea):
    """RedactCanvas を入れて拡大・縮小するための枠。

    倍率の決め方は3つ: 幅に合わせる（既定）／ページ全体／決めた倍率。
    倍率は「画面の画素 ÷ ページのポイント」で持ち、100% は 1ポイント＝1画素（ほぼ実寸）。
    Ctrl＋ホイールで、マウスの下の位置を動かさずに拡大・縮小する。
    """

    zoom_changed = pyqtSignal()

    def __init__(self, canvas: RedactCanvas, parent=None):
        super().__init__(parent)
        self.canvas = canvas
        self.mode = FIT_WIDTH
        self.zoom = 1.0
        self.setWidget(canvas)
        self.setWidgetResizable(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(420)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    # --- 倍率 ---
    def fit_scale(self, mode: str) -> float:
        pw, ph = self.canvas.page_size
        if pw <= 0 or ph <= 0:
            return 1.0
        vw = self.viewport().width() - 2 * MARGIN
        vh = self.viewport().height() - 2 * MARGIN
        if mode == FIT_PAGE:
            return max(0.05, min(vw / pw, vh / ph))
        s = vw / pw
        if ph * s > vh:   # 縦に長くなるとスクロールバーの分だけ幅が減る
            s = (vw - self.verticalScrollBar().sizeHint().width()) / pw
        return max(0.05, s)

    def current_scale(self) -> float:
        return self.zoom if self.mode == FIXED else self.fit_scale(self.mode)

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.relayout()

    def set_zoom(self, zoom: float, anchor: QPointF | None = None) -> None:
        zoom = min(max(zoom, ZOOM_STEPS[0]), ZOOM_STEPS[-1])
        page_pt = None
        if anchor is not None and not self.canvas.target_rect().isEmpty():
            page_pt = self.canvas.to_page(anchor)
            offset = anchor - QPointF(self.horizontalScrollBar().value(), self.verticalScrollBar().value())
        self.mode, self.zoom = FIXED, zoom
        self.relayout()
        if page_pt is not None:   # マウスの下にあった位置を、同じ画面位置に戻す
            t = self.canvas.target_rect()
            x = t.left() + page_pt.x() * zoom - offset.x()
            y = t.top() + page_pt.y() * zoom - offset.y()
            self.horizontalScrollBar().setValue(int(x))
            self.verticalScrollBar().setValue(int(y))

    def step_zoom(self, direction: int, anchor: QPointF | None = None) -> None:
        cur = self.current_scale()
        if direction > 0:
            nxt = next((z for z in ZOOM_STEPS if z > cur * 1.01), ZOOM_STEPS[-1])
        else:
            nxt = next((z for z in reversed(ZOOM_STEPS) if z < cur * 0.99), ZOOM_STEPS[0])
        self.set_zoom(nxt, anchor)

    def relayout(self) -> None:
        pw, ph = self.canvas.page_size
        vp = self.viewport().size()
        if pw <= 0 or ph <= 0:
            self.canvas.scale = 0.0
            self.canvas.resize(vp)
        else:
            s = self.current_scale()
            self.canvas.scale = s
            self.canvas.resize(max(vp.width(), int(pw * s) + 2 * MARGIN),
                               max(vp.height(), int(ph * s) + 2 * MARGIN))
        self.canvas.update()
        self.zoom_changed.emit()

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        if self.mode != FIXED:
            self.relayout()

    def wheelEvent(self, e):  # noqa: N802
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            dy = e.angleDelta().y()
            if dy:
                anchor = self.canvas.mapFrom(self, e.position().toPoint())
                self.step_zoom(1 if dy > 0 else -1, QPointF(anchor))
            e.accept()
            return
        super().wheelEvent(e)
