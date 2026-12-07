"""0. 墨消しの画面（PDF分割の前。任意）。

左に縮小表示の一覧、右に選んだページを大きく出し、ドラッグで黒い範囲を描く。
描いた範囲はクリックで選んで消せる。「元に戻す」で1つずつ取り消せる。
書き出すと、墨消ししたページは画像になる（core/redact.py）。元のPDFは変更しない。
"""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHBoxLayout, QLabel, QListView, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QSizePolicy, QWidget,
)

from ...core import redact, split
from .. import theme
from ..thumbs import ThumbnailLoader
from ..widgets import NoteBox, PathPicker, local_paths
from ..worker import Job
from .base import Page

VIEW_WIDTH = 1400       # 大きく出すページを描く幅（画素）。表示はこれを縮めて使う
THUMB_WIDTH = 110
MIN_DRAG_PX = 4         # これより小さいドラッグは範囲にしない（クリックとみなす）
ROLE_PAGE = Qt.ItemDataRole.UserRole + 1


def describe_boxes(boxes: dict[int, list]) -> str:
    n = sum(len(v) for v in boxes.values())
    pages = sorted(p for p, v in boxes.items() if v)
    if not n:
        return "まだ墨消しの範囲がありません。"
    shown = "・".join(str(p + 1) for p in pages[:10]) + ("…" if len(pages) > 10 else "")
    return f"{len(pages)}ページに{n}か所（{shown}ページ）"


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
        area = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        s = min(area.width() / pw, area.height() / ph)
        w, h = pw * s, ph * s
        return QRectF(area.left() + (area.width() - w) / 2, area.top() + (area.height() - h) / 2, w, h)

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
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "PDFを選ぶと、ここにページが出ます。")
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


class RedactPage(Page):
    TITLE = "0. 墨消し（必要なときだけ）"
    LEAD = ("PDF分割の前に、見せたくない部分を黒く塗りつぶします。塗った部分の文字や画像は消え、"
            "そのページは画像になります。元のPDFは変更せず、新しいフォルダに書き出します。")
    RUN_LABEL = "墨消しして書き出す"
    NEXT_LABEL = "PDF分割へ進む"
    BODY_EXPANDS = True

    def build_body(self) -> None:
        self.setAcceptDrops(True)
        self.boxes: dict[int, list[QRectF]] = {}
        self._undo: list[tuple] = []
        self._written = True
        self._sizes: list[tuple[float, float]] = []
        self._current = -1
        self._loader: ThumbnailLoader | None = None

        self.source = PathPicker("file", exts=(".pdf",))
        self.source.changed.connect(self._on_source_changed)
        self.body.addWidget(self.source)

        self.body.addWidget(NoteBox(
            "隠したい範囲をドラッグで囲みます。範囲をクリックして選ぶと「選んだ範囲を消す」で消せます。\n"
            "墨消しが要らないときは、この段階を飛ばして「1 PDF分割」へ進んでください。"))

        row = QHBoxLayout()
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(self.summary, 1)
        self.prev_button = QPushButton("前のページ")
        self.prev_button.clicked.connect(lambda: self.go_to(self._current - 1))
        self.page_label = QLabel()
        self.next_page_button = QPushButton("次のページ")
        self.next_page_button.clicked.connect(lambda: self.go_to(self._current + 1))
        self.undo_button = QPushButton("元に戻す")
        self.undo_button.clicked.connect(self.undo)
        self.remove_button = QPushButton("選んだ範囲を消す")
        self.remove_button.clicked.connect(self.remove_selected)
        self.preview_check = QCheckBox("仕上がりで見る")
        for w in (self.prev_button, self.page_label, self.next_page_button,
                  self.undo_button, self.remove_button, self.preview_check):
            row.addWidget(w)
        self.body.addLayout(row)

        area = QHBoxLayout()
        self.thumbs = QListWidget()
        self.thumbs.setViewMode(QListView.ViewMode.ListMode)
        self.thumbs.setIconSize(QSize(THUMB_WIDTH, int(THUMB_WIDTH * 1.414)))
        self.thumbs.setSpacing(4)
        self.thumbs.setFixedWidth(THUMB_WIDTH + 90)
        self.thumbs.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.thumbs.setAcceptDrops(False)
        self.thumbs.viewport().setAcceptDrops(False)
        self.thumbs.currentRowChanged.connect(self.go_to)
        area.addWidget(self.thumbs)
        self.canvas = RedactCanvas()
        self.canvas.box_drawn.connect(self.add_box)
        self.canvas.selection_changed.connect(self._update_buttons)
        self.preview_check.toggled.connect(self.canvas.set_preview)
        area.addWidget(self.canvas, 1)
        self.body.addLayout(area, 1)

        QShortcut(QKeySequence.StandardKey.Undo, self, activated=self.undo)
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self.canvas, activated=self.remove_selected)
        QShortcut(QKeySequence(Qt.Key.Key_PageDown), self, activated=lambda: self.go_to(self._current + 1))
        QShortcut(QKeySequence(Qt.Key.Key_PageUp), self, activated=lambda: self.go_to(self._current - 1))

        self._update_buttons()

    # --- 入力 ---
    def _on_source_changed(self, path: str) -> None:
        self.clear_messages()
        self._unload()
        if not path:
            return
        try:
            self._sizes = split.inspect_pdf(path)
        except ValueError as exc:
            self.show_error(str(exc))
            return
        for i in range(len(self._sizes)):
            it = QListWidgetItem(str(i + 1))
            it.setData(ROLE_PAGE, i)
            it.setToolTip(f"{i + 1}ページ目")
            self.thumbs.addItem(it)
        loader = ThumbnailLoader(path, width=THUMB_WIDTH * 2, parent=self)
        loader.page_ready.connect(self._on_thumb)
        loader.failed.connect(self.show_error)
        self._loader = loader
        loader.start()
        self.thumbs.setCurrentRow(0)
        self.status_message.emit(f"{len(self._sizes)}ページのPDFを開きました。")

    def _unload(self) -> None:
        self.stop_loading()
        self.boxes.clear()
        self._undo.clear()
        self._written = True
        self._sizes = []
        self._current = -1
        self.thumbs.blockSignals(True)
        self.thumbs.clear()
        self.thumbs.blockSignals(False)
        self.canvas.set_page(None, (0.0, 0.0), [])
        self._update_buttons()

    def _on_thumb(self, i: int, img: QImage) -> None:
        if self.sender() is not self._loader:
            return
        it = self.thumbs.item(i)
        if it is not None:
            it.setIcon(QIcon(QPixmap.fromImage(img)))

    def stop_loading(self, wait_ms: int = 3000) -> None:
        if self._loader is not None:
            self._loader.stop()
            self._loader.wait(wait_ms)
            self._loader = None

    def is_loading(self) -> bool:
        return self._loader is not None and self._loader.isRunning()

    def set_source_guarded(self, path: str) -> bool:
        """描いた範囲を書き出さずに別のPDFへ替えるときは確かめる。"""
        if path != self.source.path() and self.has_unsaved():
            ans = QMessageBox.question(self, self.TITLE, "描いた墨消しの範囲は消えます。別のPDFを開きますか？")
            if ans != QMessageBox.StandardButton.Yes:
                return False
        return self.source.set_path(path)

    def dragEnterEvent(self, e):  # noqa: N802
        paths = local_paths(e.mimeData())
        if len(paths) == 1 and self.source.accepts(paths[0]):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):  # noqa: N802
        paths = local_paths(e.mimeData())
        if len(paths) == 1 and self.set_source_guarded(paths[0]):
            e.acceptProposedAction()
        else:
            e.ignore()

    # --- ページの切り替え ---
    def page_count(self) -> int:
        return len(self._sizes)

    def go_to(self, page: int) -> None:
        if not 0 <= page < self.page_count():
            return
        if page != self._current:
            self._current = page
            try:
                w, h, stride, data = redact.render_page(self.source.path(), page, VIEW_WIDTH)
                img = QImage(data, w, h, stride, QImage.Format.Format_RGB888).copy()
            except Exception:  # noqa: BLE001 — 途中で読めなくなったPDF
                img = None
                self.show_error("ページの表示中にPDFを読めなくなりました。")
            self.canvas.selected = -1
            self.canvas.set_page(img, self._sizes[page], self.boxes.get(page, []))
        if self.thumbs.currentRow() != page:
            self.thumbs.setCurrentRow(page)
        self._update_buttons()

    # --- 範囲の編集 ---
    def add_box(self, r: QRectF) -> None:
        if self._current < 0:
            return
        self.boxes.setdefault(self._current, []).append(QRectF(r))
        self._undo.append(("add", self._current, QRectF(r)))
        self._changed()

    def remove_selected(self) -> None:
        i = self.canvas.selected
        lst = self.boxes.get(self._current, [])
        if not 0 <= i < len(lst):
            return
        r = lst.pop(i)
        self._undo.append(("remove", self._current, i, r))
        self.canvas.selected = -1
        self._changed()

    def undo(self) -> None:
        if not self._undo:
            return
        op = self._undo.pop()
        if op[0] == "add":
            _, page, r = op
            lst = self.boxes.get(page, [])
            for j in range(len(lst) - 1, -1, -1):
                if lst[j] == r:
                    del lst[j]
                    break
        else:
            _, page, i, r = op
            self.boxes.setdefault(page, []).insert(i, r)
        self.go_to(page)
        self._changed()

    def _changed(self) -> None:
        self._written = False
        self.canvas.set_boxes(self.boxes.get(self._current, []))
        for i in range(self.thumbs.count()):
            n = len(self.boxes.get(i, []))
            self.thumbs.item(i).setText(f"{i + 1}  ■{n}" if n else str(i + 1))
        self._update_buttons()

    def core_boxes(self) -> list[redact.Box]:
        return [redact.Box(p, r.left(), r.top(), r.right(), r.bottom())
                for p in sorted(self.boxes) for r in self.boxes[p]]

    def _update_buttons(self) -> None:
        n = self.page_count()
        has = n > 0
        self.prev_button.setEnabled(has and self._current > 0)
        self.next_page_button.setEnabled(has and self._current < n - 1)
        self.page_label.setText(f"{self._current + 1} / {n}" if has and self._current >= 0 else "")
        self.undo_button.setEnabled(bool(self._undo))
        self.remove_button.setEnabled(self.canvas.selected >= 0)
        self.summary.setText(describe_boxes(self.boxes) if has else "")
        self.refresh()

    # --- 実行 ---
    def can_run(self) -> bool:
        return bool(self.source.path()) and self.page_count() > 0 and any(self.boxes.values())

    def run(self) -> None:
        self.start_job(Job(redact.redact_pdf, self.source.path(), self.core_boxes()), self._done)

    def _done(self, result: redact.RedactResult) -> None:
        self._written = True
        pages = "・".join(str(p + 1) for p in result.pages)
        self.show_result(f"{result.box_count}か所を墨消ししました（{pages}ページは画像になりました）。"
                         f"出力先：{result.output_dir}",
                         result.output_dir, forward_folder=result.output_file)

    def has_unsaved(self) -> bool:
        return not self._written and any(self.boxes.values())

    def unsaved_message(self) -> str:
        return "描いた墨消しの範囲をまだ書き出していません。"

    def shutdown(self) -> None:
        self.stop_loading()
