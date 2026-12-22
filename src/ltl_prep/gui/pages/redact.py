"""墨消しの画面（証拠一覧からの寄り道。必要なときだけ）。

証拠番号付与の一覧で1件を選んで「墨消しする」を押すと、ここに開く。墨消し済みの件なら、
墨消し前のPDFと前回の範囲を開き直す（墨消し済みのPDFの上に重ねない）。
書き出しが通ったら、結果を一覧の元の1件に入れて一覧へ戻る。描きかけの範囲は一覧のその件に
残るので、ほかの画面へ移っても失わない（番号を付ける前に必ず知らせる）。

左に縮小表示の一覧、右に選んだページを大きく出し、ドラッグで黒い範囲を描く。
ページは既定で「幅に合わせる」で大きく出し、拡大・縮小できる（ボタン、Ctrl＋ホイール、Ctrl＋＋／－）。
拡大したときは、その大きさに合わせて描き直すので、細かい文字も読める。
描いた範囲はクリックで選んで消せる。「元に戻す」で1つずつ取り消せる。
書き出すと、墨消ししたページは画像になる（core/redact.py）。元のPDFは変更しない。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, QSignalBlocker, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QIcon, QImage, QKeySequence, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHBoxLayout, QLabel, QListView, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QVBoxLayout,
)

from ...core import evidence_set as es
from ...core import redact, split
from ..redact_canvas import FIT_PAGE, FIT_WIDTH, ZOOM_STEPS, RedactCanvas, RedactView
from ..thumbs import ThumbnailLoader
from ..widgets import NoteBox, rgb_image
from ..worker import Job
from .base import Page

VIEW_WIDTH = 1400       # 大きく出すページを最初に描く幅（画素）。拡大して足りなくなったら描き直す
THUMB_WIDTH = 110
ROLE_PAGE = Qt.ItemDataRole.UserRole + 1


def describe_boxes(boxes: dict[int, list]) -> str:
    n = sum(len(v) for v in boxes.values())
    pages = sorted(p for p, v in boxes.items() if v)
    if not n:
        return "まだ墨消しの範囲がありません。"
    shown = "・".join(str(p + 1) for p in pages[:10]) + ("…" if len(pages) > 10 else "")
    return f"{len(pages)}ページに{n}か所（{shown}ページ）"


class RedactPage(Page):
    TITLE = "墨消し"
    LEAD = ("見せたくない部分を黒く塗りつぶします。塗った部分の文字や画像は消え、そのページは画像になります。"
            "元のPDFは変更しません。")
    RUN_LABEL = "墨消しして一覧に戻る"
    BACK_LABEL = "やめる"
    BODY_EXPANDS = True

    detour_finished = pyqtSignal(str)   # 一覧へ戻る（結果の文。やめたときは ""）

    def build_body(self) -> None:
        self.evidence: es.EvidenceSet | None = self.context.get("evidence")
        self.entry_id: int | None = None
        self.source_path = ""
        self.boxes: dict[int, list[QRectF]] = {}
        self._committed: tuple[redact.Box, ...] = ()
        self._undo: list[tuple] = []
        self._sizes: list[tuple[float, float]] = []
        self._current = -1
        self._loader: ThumbnailLoader | None = None
        self._run_boxes: list[redact.Box] = []

        self.body.addWidget(NoteBox(
            "隠したい範囲をドラッグで囲みます。範囲をクリックして選ぶと「選んだ範囲を消す」で消せます。"))

        row = QHBoxLayout()
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(self.summary, 1)
        self.prev_button = QPushButton("前のページ")
        self.page_label = QLabel()
        self.next_page_button = QPushButton("次のページ")
        self.undo_button = QPushButton("元に戻す")
        self.remove_button = QPushButton("選んだ範囲を消す")
        self.preview_check = QCheckBox("仕上がりで見る")
        self.prev_button.clicked.connect(self.previous_page)
        self.next_page_button.clicked.connect(self.next_page)
        self.undo_button.clicked.connect(self.undo)
        self.remove_button.clicked.connect(self.remove_selected)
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
        self.view = RedactView(self.canvas)
        self.view.setAccessibleName("墨消しするページ（拡大・縮小できます）")
        self.view.zoom_changed.connect(self._on_zoom_changed)
        right = QVBoxLayout()
        right.setSpacing(6)
        right.addLayout(self._zoom_row())
        right.addWidget(self.view, 1)
        area.addLayout(right, 1)
        self.body.addLayout(area, 1)
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(150)   # 拡大を続けている間は描き直さない
        self._render_timer.timeout.connect(self._ensure_resolution)

        for key, fn in ((QKeySequence.StandardKey.ZoomIn, self.zoom_in), ("Ctrl+=", self.zoom_in),
                        (QKeySequence.StandardKey.ZoomOut, self.zoom_out), ("Ctrl+0", self.fit_width),
                        (QKeySequence.StandardKey.Undo, self.undo), (Qt.Key.Key_PageDown, self.next_page),
                        (Qt.Key.Key_PageUp, self.previous_page)):
            # StandardKey はそのまま渡す（QKeySequence に包むと、2つ目以降のキーの組み合わせが効かなくなる）
            QShortcut(key if isinstance(key, QKeySequence.StandardKey) else QKeySequence(key), self, activated=fn)
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self.canvas, activated=self.remove_selected)

        self._update_buttons()

    def _zoom_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        self.zoom_out_button = QPushButton("－")
        self.zoom_out_button.setToolTip("縮小（Ctrl＋－、Ctrl＋ホイール）")
        self.zoom_out_button.setAccessibleName("縮小")
        self.zoom_out_button.clicked.connect(self.zoom_out)
        self.zoom_label = QLabel()
        self.zoom_label.setMinimumWidth(48)
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_in_button = QPushButton("＋")
        self.zoom_in_button.setToolTip("拡大（Ctrl＋＋、Ctrl＋ホイール）")
        self.zoom_in_button.setAccessibleName("拡大")
        self.zoom_in_button.clicked.connect(self.zoom_in)
        self.fit_width_button = QPushButton("幅に合わせる")
        self.fit_width_button.setToolTip("ページの幅を画面いっぱいに（Ctrl＋0）")
        self.fit_width_button.clicked.connect(self.fit_width)
        self.fit_page_button = QPushButton("ページ全体")
        self.fit_page_button.clicked.connect(lambda: self.view.set_mode(FIT_PAGE))
        for w in (self.zoom_out_button, self.zoom_label, self.zoom_in_button):
            row.addWidget(w)
        row.addSpacing(8)
        row.addWidget(self.fit_width_button)
        row.addWidget(self.fit_page_button)
        row.addStretch(1)
        return row

    def zoom_in(self) -> None:
        self.view.step_zoom(1)

    def zoom_out(self) -> None:
        self.view.step_zoom(-1)

    def fit_width(self) -> None:
        self.view.set_mode(FIT_WIDTH)

    def _on_zoom_changed(self) -> None:
        has = self.page_count() > 0
        s = self.view.current_scale()
        self.zoom_label.setText(f"{round(s * 100)}%" if has else "")
        for w in (self.zoom_out_button, self.zoom_in_button, self.fit_width_button, self.fit_page_button):
            w.setEnabled(has)
        if has:
            self.zoom_out_button.setEnabled(s > ZOOM_STEPS[0] * 1.01)
            self.zoom_in_button.setEnabled(s < ZOOM_STEPS[-1] * 0.99)
            self._render_timer.start()

    def _needed_width(self) -> int:
        """いまの倍率で、ぼやけずに描くのに要る画像の幅（画素）。"""
        pw = self.canvas.page_size[0]
        dpr = self.view.devicePixelRatioF() or 1.0
        return min(redact.MAX_VIEW_WIDTH, max(VIEW_WIDTH, int(pw * self.view.current_scale() * dpr)))

    def _ensure_resolution(self) -> None:
        img = self.canvas.image
        if self._current < 0 or img is None or img.isNull():
            return
        need = self._needed_width()
        if img.width() < need * 0.9:
            self._load_image(self._current, need)

    def _load_image(self, page: int, width: int) -> bool:
        try:
            w, h, stride, data = redact.render_page(self.source_path, page, width)
            self.canvas.image = rgb_image(w, h, stride, data)
        except Exception:  # noqa: BLE001 — 途中で読めなくなったPDF
            self.canvas.image = None
            self.show_error("ページの表示中にPDFを読めなくなりました。")
            return False
        self.canvas.update()
        return True

    # --- 一覧の1件を開く・閉じる ---
    def is_open(self) -> bool:
        return self.entry_id is not None

    def open_entry(self, entry_id: int, path: str, boxes=(), committed=()) -> bool:
        """一覧の1件を開く。path は墨消し前のPDF、boxes は描きかけか前回の範囲。"""
        self.clear_messages()
        try:
            sizes = split.inspect_pdf(path)
        except ValueError as exc:
            self.show_error(str(exc))
            return False
        self._unload()
        self.entry_id, self.source_path = entry_id, path
        self._committed = tuple(committed)
        self._sizes = sizes
        for b in boxes:
            self.boxes.setdefault(b.page, []).append(QRectF(QPointF(b.x0, b.y0), QPointF(b.x1, b.y1)))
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
        self._update_title()
        self._refresh_marks()
        self.thumbs.setCurrentRow(0)
        self.status_message.emit(f"{len(self._sizes)}ページのPDFを開きました。")
        return True

    def close_entry(self) -> None:
        self._unload()
        self.entry_id = None
        self.source_path = ""
        self._committed = ()
        self._update_title()

    def _update_title(self) -> None:
        self.title_label.setText(f"墨消し：{Path(self.source_path).name}" if self.is_open() else self.TITLE)

    def on_back(self) -> None:
        """やめる：描きかけを捨てて一覧へ戻る（確かめてから）。"""
        if self.is_busy():
            return
        if self.is_open() and self._draft_differs():
            ans = QMessageBox.question(self, "墨消し", "描いた範囲を捨てて、一覧に戻りますか？\n（書き出していない範囲は消えます）")
            if ans != QMessageBox.StandardButton.Yes:
                return
        if self.evidence is not None and self.entry_id is not None:
            self.evidence.set_draft(self.entry_id, None)
        self.close_entry()
        self.detour_finished.emit("")

    def _draft_differs(self) -> bool:
        return tuple(self.core_boxes()) != tuple(self._committed)

    def _unload(self) -> None:
        self.stop_loading()
        self.boxes.clear()
        self._undo.clear()
        self._sizes = []
        self._current = -1
        with QSignalBlocker(self.thumbs):
            self.thumbs.clear()
        self.canvas.set_page(None, (0.0, 0.0), [])
        self.view.relayout()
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

    # --- ページの切り替え ---
    def page_count(self) -> int:
        return len(self._sizes)

    def next_page(self) -> None:
        self.go_to(self._current + 1)

    def previous_page(self) -> None:
        self.go_to(self._current - 1)

    def go_to(self, page: int) -> None:
        if not 0 <= page < self.page_count():
            return
        if page != self._current:
            self._current = page
            self.canvas.selected = -1
            self.canvas.set_page(None, self._sizes[page], self.boxes.get(page, []))
            self.view.relayout()      # 倍率はページをめくっても保つ（幅に合わせる等はページの大きさで決め直す）
            self._load_image(page, self._needed_width())
            self.view.verticalScrollBar().setValue(0)
        if self.thumbs.currentRow() != page:
            self.thumbs.setCurrentRow(page)
        self._update_buttons()

    # --- 範囲の編集 ---
    def add_box(self, r: QRectF) -> None:
        if self._current < 0 or self.is_busy():
            return
        self.boxes.setdefault(self._current, []).append(QRectF(r))
        self._undo.append(("add", self._current, QRectF(r)))
        self._changed()

    def remove_selected(self) -> None:
        if self.is_busy():
            return
        i = self.canvas.selected
        lst = self.boxes.get(self._current, [])
        if not 0 <= i < len(lst):
            return
        r = lst.pop(i)
        self._undo.append(("remove", self._current, i, r))
        self.canvas.selected = -1
        self._changed()

    def undo(self) -> None:
        if not self._undo or self.is_busy():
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
        self.canvas.set_boxes(self.boxes.get(self._current, []))
        if self.evidence is not None and self.entry_id is not None:
            boxes = tuple(self.core_boxes())
            draft = es.Draft(es.DRAFT_REDACT, boxes=boxes) if self._draft_differs() else None
            self.evidence.set_draft(self.entry_id, draft)
        self._refresh_marks()

    def _refresh_marks(self) -> None:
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
        busy = self.is_busy()
        self.undo_button.setEnabled(bool(self._undo) and not busy)
        self.remove_button.setEnabled(self.canvas.selected >= 0 and not busy)
        self.summary.setText(describe_boxes(self.boxes) if has else "")
        self._on_zoom_changed()
        self.refresh()

    # --- 実行 ---
    def can_run(self) -> bool:
        if not (self.is_open() and self.page_count() > 0 and any(self.boxes.values())):
            return False
        return self.evidence is None or not self.evidence.locked

    def set_busy(self, busy: bool) -> None:
        super().set_busy(busy)
        self.canvas.setEnabled(not busy)   # 描けないようにする（H1）
        if not busy:
            self._update_buttons()

    def run(self) -> None:
        if self.evidence is None:
            return
        try:
            work = self.evidence.ensure_work_dir()
        except (OSError, ValueError) as exc:
            self.show_error(f"作業フォルダを作れませんでした：{exc}")
            return
        self._run_boxes = self.core_boxes()
        self.start_job(Job(redact.redact_pdf, self.source_path, self._run_boxes, str(work)), self._done)

    def _done(self, result: redact.RedactResult) -> None:
        if self.core_boxes() != self._run_boxes or self.evidence is None:
            # 書き出しを始めた後に範囲が変わった（レビュー H1）。足した範囲が入っていない出力を一覧に入れない
            self.show_error("書き出しの間に範囲が変わったため、一覧には入れていません。"
                            "範囲を確かめて、もう一度「墨消しして一覧に戻る」を押してください。")
            return
        try:
            self.evidence.commit_redact(self.entry_id, self._run_boxes, result.output_file)
        except (ValueError, es.LockedError) as exc:
            self.show_error(str(exc))
            return
        pages = "・".join(str(p + 1) for p in result.pages)
        msg = (f"{Path(self.source_path).name} の{result.box_count}か所を墨消ししました"
               f"（{pages}ページは画像になりました）。")
        if self.evidence.retire_errors:
            msg += " 旧版に移せなかったもの：" + "、".join(self.evidence.retire_errors)
        self.close_entry()
        self.detour_finished.emit(msg)

    def shutdown(self) -> None:
        self.stop_loading()
