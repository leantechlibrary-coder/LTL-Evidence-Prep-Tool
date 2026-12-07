"""2. 証拠番号付与の画面。

並び順で番号を振る（移植元 pdf_evidence_marker.py の操作を引き継ぐ）。
  - ドラッグか「↑」「↓」で並べ替え
  - 「枝番にする」で直前のファイルと同じ番号の枝番に
  - 「↻ 右90°」で向きを直す（保存時に反映。元ファイルは変えない）
番号の一覧は常に表示し、確認ダイアログは出さない（出力は毎回新しいフォルダ）。

既存の証拠説明書があるときは「証拠説明書から並べる…」で、説明書の表とPDFの中身を
PCの中だけで突き合わせ（core/order_hints.py）、並び順・枝番・種別・開始番号の候補を入れる。
確信度が高くない行は黄色にして、人が確かめて直す。確定は「番号を付ける」を押したとき。
"""

from __future__ import annotations

import os
from pathlib import Path

from PyQt6.QtCore import QItemSelectionModel, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QFont, QFontMetricsF, QImage, QPainter, QPixmap, QTransform
from PyQt6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFrame,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
    QPushButton, QRadioButton, QSpinBox, QStyle, QStyledItemDelegate, QToolButton, QVBoxLayout,
    QWidgetAction,
)

from ...core import order_hints, rename_input, split, stamp
from .. import theme
from ..widgets import NoteBox, PathPicker, error_label, local_paths, sub_label
from ..worker import Job
from .base import Page

ROLE_PATH = Qt.ItemDataRole.UserRole + 1
ROLE_BRANCH = Qt.ItemDataRole.UserRole + 2
ROLE_ROTATE = Qt.ItemDataRole.UserRole + 3
ROLE_LABEL = Qt.ItemDataRole.UserRole + 4    # 刻印する番号（表示用）
ROLE_HINT = Qt.ItemDataRole.UserRole + 5     # 証拠説明書との突き合わせ（order_hints.OrderHint）

COLORS = {"赤": (1, 0, 0), "黒": (0, 0, 0), "青": (0, 0, 1)}
STYLES = {"001（例：甲001）": "num3", "第1号証（例：甲第1号証）": "gou"}
NUMBER_COL_WIDTH = 150
PREVIEW_WIDTH = 220
MAX_ERRORS_SHOWN = 10
MAX_WARNINGS_SHOWN = 4
HINT_COL_WIDTH = 130
ORDER_NOTE = ("完成した証拠説明書がある場合に、その号証・標目・作成日・作成者を読み取ってPDFを並べ替え、"
              "証拠番号の候補を入れます。PCの中だけで調べ、AIは使いません。確かめてから「番号を付ける」を押してください。")
CHECK_LEVELS = (order_hints.MID, order_hints.LOW, order_hints.NONE)   # 黄色にして確かめてもらう確信度


def hint_tooltip(path: str, hint) -> str:
    if hint is None:
        return path
    if hint.row is None:
        head = "証拠説明書の行が見つかりません"
    else:
        head = f"証拠説明書：{hint.row.label}　{hint.row.title}（確信度：{hint.level}）"
    lines = [path, head] + [f"・{r}" for r in hint.reasons if hint.row is not None]
    return "\n".join(lines)


def describe_order(est, plan) -> str:
    levels = (order_hints.HIGH, order_hints.MID, order_hints.LOW)
    counts = {lv: sum(1 for h in est.hints if h.level == lv) for lv in levels}
    none = sum(1 for h in est.hints if h.row is None)
    detail = "・".join(f"{lv}{n}" for lv, n in counts.items() if n)
    text = f"証拠説明書と突き合わせて並べ替えました（確信度 {detail or 'なし'}"
    text += f"・見つからない{none}）。" if none else "）。"
    if any(h.level in CHECK_LEVELS for h in est.hints):
        text += "黄色の行は確かめてください。"
    if est.missing_rows:
        labels = "、".join(r.label for r in est.missing_rows[:5])
        more = f" ほか{len(est.missing_rows) - 5}件" if len(est.missing_rows) > 5 else ""
        text += f"\n説明書にあってPDFが見つからない号証：{labels}{more}"
    if est.ocr_files:
        text += f"\nテキスト層のないPDF{est.ocr_files}件は、1ページ目の上半分をPCの中でOCRして読みました。"
    if est.skipped_cells:
        text += f"\n読めなかった号証の欄が{est.skipped_cells}行あります（範囲の表記など）。"
    for w in plan.warnings[:MAX_WARNINGS_SHOWN]:
        text += "\n" + w
    if len(plan.warnings) > MAX_WARNINGS_SHOWN:
        text += f"\n…ほか{len(plan.warnings) - MAX_WARNINGS_SHOWN}件"
    return text


class _RowDelegate(QStyledItemDelegate):
    """1行を「番号｜ファイル名｜回転」の形で描く。"""

    def sizeHint(self, option, index):  # noqa: N802
        return QSize(0, int(option.fontMetrics.height() * 1.9))

    def paint(self, p: QPainter, option, index):
        p.save()
        r = option.rect
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hint = index.data(ROLE_HINT)
        check = hint is not None and hint.level in CHECK_LEVELS
        if selected:
            bg = theme.SELECTED_ROW
        elif check:
            bg = theme.NOTE_BG   # 確かめてほしい行（文字でも「要確認」と出す）
        else:
            bg = theme.PANEL
        p.fillRect(r, QColor(bg))
        p.setPen(QColor(theme.BORDER))
        p.drawLine(r.bottomLeft(), r.bottomRight())

        branch = bool(index.data(ROLE_BRANCH))
        label = index.data(ROLE_LABEL) or ""
        num_rect = QRect(r.left() + 10, r.top(), NUMBER_COL_WIDTH - 10, r.height())
        f = QFont(p.font())
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(theme.TEXT))
        p.drawText(num_rect, Qt.AlignmentFlag.AlignVCenter, ("└ " if branch else "") + label)

        f.setBold(False)
        p.setFont(f)
        rot = int(index.data(ROLE_ROTATE) or 0)
        rot_w = 70 if rot else 0
        hint_w = HINT_COL_WIDTH if hint is not None else 0
        name_rect = QRect(r.left() + NUMBER_COL_WIDTH, r.top(),
                          r.width() - NUMBER_COL_WIDTH - rot_w - hint_w - 8, r.height())
        name = Path(index.data(ROLE_PATH) or "").name
        p.drawText(name_rect, Qt.AlignmentFlag.AlignVCenter,
                   option.fontMetrics.elidedText(name, Qt.TextElideMode.ElideMiddle, name_rect.width()))
        if hint is not None:
            p.setPen(QColor(theme.TEXT if check else theme.SUBTEXT))
            text = "要確認（説明書にない）" if hint.row is None else (
                f"要確認（{hint.level}）" if check else "説明書と一致")
            p.drawText(QRect(r.right() - rot_w - hint_w, r.top(), hint_w - 8, r.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                       option.fontMetrics.elidedText(text, Qt.TextElideMode.ElideRight, hint_w - 8))
        if rot:
            p.setPen(QColor(theme.NAV_SELECTED))
            p.drawText(QRect(r.right() - rot_w, r.top(), rot_w - 8, r.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, f"↻{rot}°")
        if option.state & QStyle.StateFlag.State_HasFocus:
            p.setPen(QColor(theme.TEXT))
            p.drawRect(r.adjusted(1, 1, -2, -2))
        p.restore()


class EvidenceList(QListWidget):
    """ドラッグで並べ替えられるファイルの一覧。

    移植元の DraggableListWidget と同じく、ドロップでは元の項目を取り出して差し込み直す
    （Qt 標準の移動に任せると項目が作り直され、付けた印が消えることがあるため）。
    受け付けたドロップは IgnoreAction にする（MoveAction だとドラッグ元の後始末で
    移動済みの行が消える）。
    """

    reordered = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDropIndicatorShown(True)
        self.setItemDelegate(_RowDelegate(self))

    def dropEvent(self, event):  # noqa: N802
        if event.source() is not self:
            event.ignore()   # 外からのドロップは画面全体で受ける
            return
        selected = self.selectedItems()
        if not selected:
            event.ignore()
            return
        drop_item = self.itemAt(event.position().toPoint())
        if drop_item is None:
            drop_row = self.count()
        else:
            drop_row = self.row(drop_item)
            if self.dropIndicatorPosition() == QAbstractItemView.DropIndicatorPosition.BelowItem:
                drop_row += 1
        self.move_rows(sorted(self.row(it) for it in selected), drop_row)
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.accept()

    def move_rows(self, rows: list[int], drop_row: int) -> None:
        """rows（昇順）の行を drop_row の位置へまとめて移す。"""
        shift = sum(1 for r in rows if r < drop_row)
        taken = [self.takeItem(r) for r in sorted(rows, reverse=True)]
        taken.reverse()
        target = max(0, min(drop_row - shift, self.count()))
        for i, it in enumerate(taken):
            self.insertItem(target + i, it)
        self.clearSelection()
        for it in taken:
            it.setSelected(True)
        if taken:
            self.setCurrentItem(taken[0], QItemSelectionModel.SelectionFlag.NoUpdate)
        self.reordered.emit()

    def entries(self) -> list[dict]:
        return [{"path": self.item(i).data(ROLE_PATH),
                 "branch": bool(self.item(i).data(ROLE_BRANCH)),
                 "rotate": int(self.item(i).data(ROLE_ROTATE) or 0)}
                for i in range(self.count())]

    def add_path(self, path: str) -> None:
        it = QListWidgetItem()
        it.setData(ROLE_PATH, path)
        it.setData(ROLE_BRANCH, False)
        it.setData(ROLE_ROTATE, 0)
        it.setToolTip(path)
        self.addItem(it)

    def apply_order(self, entries: list[dict], hints: dict) -> None:
        """entries（{"path", "branch"} の並び）のとおりに並べ直し、突き合わせの結果を付ける。

        回転などの印は引き継ぐ。entries にないファイルは最後に残す（消さない）。
        """
        items = {}
        while self.count():
            it = self.takeItem(0)
            items.setdefault(it.data(ROLE_PATH), []).append(it)
        for e in entries:
            bucket = items.get(e["path"])
            if not bucket:
                continue
            it = bucket.pop(0)
            it.setData(ROLE_BRANCH, bool(e.get("branch")))
            self.addItem(it)
        for bucket in items.values():
            for it in bucket:
                self.addItem(it)
        for i in range(self.count()):
            it = self.item(i)
            hint = hints.get(it.data(ROLE_PATH))
            it.setData(ROLE_HINT, hint)
            it.setToolTip(hint_tooltip(it.data(ROLE_PATH), hint))
        self.reordered.emit()


class StampPage(Page):
    TITLE = "2. 証拠番号付与"
    LEAD = "各PDFの1ページ目の右上に「甲001」などの番号を入れます。元のPDFは変更せず、新しいフォルダに書き出します。"
    RUN_LABEL = "番号を付ける"
    NEXT_LABEL = "証拠説明書へ進む"
    BODY_EXPANDS = True

    # --- 組み立て ---
    def build_body(self) -> None:
        self.setAcceptDrops(True)

        top = QHBoxLayout()
        self.folder = PathPicker("folder")
        self.folder.changed.connect(self._on_folder_changed)
        top.addWidget(self.folder, 1)
        self.add_button = QPushButton("ファイルを追加…")
        self.add_button.clicked.connect(self._add_files)
        top.addWidget(self.add_button)
        # 使う場面が限られる機能は「▾」のメニューにしまい、画面を増やさない
        self.more_button = QToolButton()
        self.more_button.setText("▾")
        self.more_button.setToolTip("そのほかの操作")
        self.more_button.setAccessibleName("そのほかの操作")
        self.more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.more_button)
        self.order_action = QAction("証拠説明書から並べる…", menu)
        self.order_action.triggered.connect(self._choose_schedule)
        menu.addAction(self.order_action)
        note = QLabel(ORDER_NOTE)
        note.setObjectName("menuNote")
        note.setWordWrap(True)
        note.setFixedWidth(320)
        note.setContentsMargins(24, 0, 12, 8)
        note.setStyleSheet(f"color: {theme.SUBTEXT};")
        note_action = QWidgetAction(menu)
        note_action.setDefaultWidget(note)
        menu.addAction(note_action)
        self.more_button.setMenu(menu)
        top.addWidget(self.more_button)
        self.body.addLayout(top)
        self.order_label = sub_label()
        self.order_label.setTextFormat(Qt.TextFormat.PlainText)
        self.order_label.hide()
        self.body.addWidget(self.order_label)

        self.body.addWidget(NoteBox(
            "上から順に番号を振ります。ドラッグか「↑」「↓」で並べ替えてください。\n"
            "枝番にしたいファイルは選んで「枝番にする」を押すと、直前のファイルと同じ番号の枝番になります。"))

        mid = QHBoxLayout()
        self.list = EvidenceList()
        self.list.reordered.connect(self._renumber)
        self.list.itemSelectionChanged.connect(self._on_selection)
        mid.addWidget(self.list, 3)

        buttons = QVBoxLayout()
        self.up_button = QPushButton("↑ 上へ")
        self.down_button = QPushButton("↓ 下へ")
        self.branch_button = QPushButton("枝番にする")
        self.unbranch_button = QPushButton("枝番を解除")
        self.rotate_button = QPushButton("↻ 右90°")
        self.rotate_button.setToolTip("選んだファイルを右に90度回します。4回で元に戻ります。\n"
                                      "回転は書き出すときに反映し、元のファイルは変更しません。")
        self.remove_button = QPushButton("一覧から外す")
        self.remove_button.setToolTip("一覧から外すだけで、ファイルは削除しません。")
        for b, fn in ((self.up_button, lambda: self._move(-1)),
                      (self.down_button, lambda: self._move(1)),
                      (self.branch_button, lambda: self._set_branch(True)),
                      (self.unbranch_button, lambda: self._set_branch(False)),
                      (self.rotate_button, self._rotate),
                      (self.remove_button, self._remove)):
            b.clicked.connect(fn)
            buttons.addWidget(b)
        buttons.addStretch(1)
        mid.addLayout(buttons)

        prev = QVBoxLayout()
        self.preview = QLabel()
        self.preview.setObjectName("preview")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setFixedWidth(PREVIEW_WIDTH + 20)
        self.preview.setMinimumHeight(200)
        prev.addWidget(self.preview, 1)
        self.preview_caption = sub_label()
        self.preview_caption.setFixedWidth(PREVIEW_WIDTH + 20)
        self.preview_caption.setTextFormat(Qt.TextFormat.PlainText)
        prev.addWidget(self.preview_caption)
        mid.addLayout(prev)
        self.body.addLayout(mid, 1)

        self.body.addWidget(self._build_settings())
        self.summary_error = error_label()
        self.summary_error.hide()
        self.body.addWidget(self.summary_error)

        self._renumber()
        self._on_selection()

    def _build_settings(self) -> QFrame:
        box = QFrame()
        box.setObjectName("panel")
        g = QGridLayout(box)
        g.setContentsMargins(12, 10, 12, 10)
        g.setHorizontalSpacing(10)

        g.addWidget(QLabel("種別"), 0, 0)
        kinds = QHBoxLayout()
        self.kind_group = QButtonGroup(self)
        self.kind_kou = QRadioButton("甲")
        self.kind_otsu = QRadioButton("乙")
        self.kind_other = QRadioButton("その他")
        self.kind_kou.setChecked(True)
        for i, b in enumerate((self.kind_kou, self.kind_otsu, self.kind_other)):
            self.kind_group.addButton(b, i)
            kinds.addWidget(b)
        self.other_prefix = QLineEdit()
        self.other_prefix.setPlaceholderText("例：乙A、疎甲")
        self.other_prefix.setMaxLength(10)
        self.other_prefix.setFixedWidth(120)
        self.other_prefix.setEnabled(False)
        kinds.addWidget(self.other_prefix)
        kinds.addStretch(1)
        g.addLayout(kinds, 0, 1)

        g.addWidget(QLabel("開始番号"), 0, 2)
        self.start_number = QSpinBox()
        self.start_number.setRange(1, stamp.MAX_MAIN_NUMBER)
        g.addWidget(self.start_number, 0, 3)

        g.addWidget(QLabel("印字書式"), 1, 0)
        style_row = QHBoxLayout()
        self.style_combo = QComboBox()
        self.style_combo.addItems(list(STYLES))
        style_row.addWidget(self.style_combo)
        style_row.addWidget(sub_label("ファイル名は書式によらず「甲001.pdf」の形"), 1)
        g.addLayout(style_row, 1, 1)

        self.print_check = QCheckBox("番号を印字する")
        self.print_check.setChecked(True)
        self.print_check.setToolTip("外すと、印字せずにファイル名だけを番号にそろえます。")
        g.addWidget(self.print_check, 1, 2)
        font_row = QHBoxLayout()
        self.font_size = QSpinBox()
        self.font_size.setRange(8, 72)
        self.font_size.setValue(16)
        self.font_size.setSuffix(" pt")
        self.color_combo = QComboBox()
        self.color_combo.addItems(list(COLORS))
        font_row.addWidget(self.font_size)
        font_row.addWidget(self.color_combo)
        font_row.addStretch(1)
        g.addLayout(font_row, 1, 3)
        g.setColumnStretch(1, 1)

        self.kind_group.idToggled.connect(lambda _i, on: on and self._renumber())
        self.kind_other.toggled.connect(self.other_prefix.setEnabled)
        self.other_prefix.textChanged.connect(lambda _t: self._renumber())
        self.start_number.valueChanged.connect(lambda _v: self._renumber())
        self.style_combo.currentIndexChanged.connect(lambda _i: self._renumber())
        self.print_check.toggled.connect(self._on_print_toggled)
        self.font_size.valueChanged.connect(lambda _v: self._update_preview())
        self.color_combo.currentIndexChanged.connect(lambda _i: self._update_preview())
        return box

    # --- 入力 ---
    def _on_folder_changed(self, folder: str) -> None:
        self.clear_messages()
        self.list.clear()
        self.order_label.hide()
        if folder:
            try:
                pdfs = stamp.list_pdfs(folder)
            except ValueError as exc:
                self.show_error(str(exc))
                pdfs = []
            for p in pdfs:
                self.list.add_path(str(p))
            if not pdfs and folder:
                self.show_error("このフォルダにはPDFがありません。")
            else:
                self.status_message.emit(f"{len(pdfs)}個のPDFを読み込みました。")
        self._renumber()
        if self.list.count():
            self.list.setCurrentRow(0)

    def accept_input(self, folder: str, schedule_file: str = "") -> None:
        if self.folder.path() and os.path.normpath(folder) == self.folder.path():
            self._on_folder_changed(self.folder.path())   # 同じフォルダでも読み直す
        else:
            self.folder.set_path(folder)

    def _add_files(self) -> None:
        start = self.folder.path() or str(Path.home())
        files, _ = QFileDialog.getOpenFileNames(self, "PDFを追加", start, "PDF (*.pdf)")
        self.add_files(files)

    def add_files(self, files: list[str]) -> None:
        added = 0
        for f in files:
            p = Path(f)
            if p.is_file() and p.suffix.lower() == ".pdf":
                self.list.add_path(str(p))
                added += 1
        if added:
            self._renumber()

    def dragEnterEvent(self, e):  # noqa: N802
        paths = local_paths(e.mimeData())
        if paths and all(Path(p).is_dir() or Path(p).suffix.lower() == ".pdf" for p in paths):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):  # noqa: N802
        """フォルダ1つのドロップは読み込み直し、PDFのドロップは一覧の末尾に追加。"""
        paths = local_paths(e.mimeData())
        dirs = [p for p in paths if Path(p).is_dir()]
        if len(dirs) == 1 and len(paths) == 1:
            self.accept_input(dirs[0])
            e.acceptProposedAction()
        elif not dirs:
            self.add_files(paths)
            e.acceptProposedAction()
        else:
            e.ignore()
            self.show_error("フォルダは1つずつドロップしてください。")

    # --- 証拠説明書からの候補 ---
    def _choose_schedule(self) -> None:
        start = self.folder.path() or str(Path.home())
        exts = " ".join(f"*{e}" for e in rename_input.SUPPORTED_EXTS)
        path, _ = QFileDialog.getOpenFileName(self, "証拠説明書を選ぶ", start, f"証拠説明書 ({exts})")
        if path:
            self.order_from_schedule(path)

    def order_from_schedule(self, schedule_path: str) -> bool:
        paths = [e["path"] for e in self.list.entries()]
        if not paths:
            self.show_error("先にPDFのフォルダを選んでください。")
            return False
        self.clear_messages()
        job = Job(order_hints.estimate_order, schedule_path, paths, with_progress=True)
        return self.start_job(job, self._order_done)

    def _order_done(self, est) -> None:
        plan = order_hints.plan_from_estimate(est)
        hints = {h.path: h for h in est.hints}
        if plan.prefix == "甲":
            self.kind_kou.setChecked(True)
        elif plan.prefix == "乙":
            self.kind_otsu.setChecked(True)
        else:
            self.kind_other.setChecked(True)
            self.other_prefix.setText(plan.prefix)
        self.start_number.setValue(max(1, min(plan.start, stamp.MAX_MAIN_NUMBER)))
        self.list.apply_order(plan.entries, hints)
        self.order_label.setText(describe_order(est, plan))
        self.order_label.show()
        self.status_message.emit("証拠説明書と突き合わせました。")

    # --- 一覧の操作 ---
    def _selected_rows(self) -> list[int]:
        return sorted(self.list.row(it) for it in self.list.selectedItems())

    def _move(self, delta: int) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        if delta < 0 and rows[0] > 0:
            self.list.move_rows(rows, rows[0] - 1)
        elif delta > 0 and rows[-1] < self.list.count() - 1:
            self.list.move_rows(rows, rows[-1] + 2)

    def _set_branch(self, on: bool) -> None:
        for r in self._selected_rows():
            if on and r == 0:
                continue   # 先頭は親がいないので枝番にできない
            self.list.item(r).setData(ROLE_BRANCH, on)
        self._renumber()

    def _rotate(self) -> None:
        rows = self._selected_rows()
        if len(rows) != 1:
            # 複数を一度に回すと、見えないまま向きが変わるので1件ずつに限る（移植元と同じ）
            self.show_error("回転は1件ずつ行ってください。")
            return
        it = self.list.item(rows[0])
        it.setData(ROLE_ROTATE, (int(it.data(ROLE_ROTATE) or 0) + 90) % 360)
        self._update_preview()

    def _remove(self) -> None:
        for r in reversed(self._selected_rows()):
            self.list.takeItem(r)
        self._renumber()

    # --- 番号と表示 ---
    def current_prefix(self) -> str:
        if self.kind_kou.isChecked():
            return "甲"
        if self.kind_otsu.isChecked():
            return "乙"
        return self.other_prefix.text().strip()

    def current_style(self) -> str:
        return STYLES[self.style_combo.currentText()]

    def current_plan(self) -> list[dict]:
        """今の一覧と設定から刻印計画を作る。不正なら ValueError。"""
        return stamp.build_order_plan(self.list.entries(), self.current_prefix(),
                                      self.start_number.value(), self.current_style())

    def _renumber(self) -> None:
        self._plan_error = ""
        try:
            plan = self.current_plan() if self.list.count() else []
        except ValueError as exc:
            plan = []
            self._plan_error = str(exc)
        entries = self.list.entries()
        for i in range(self.list.count()):
            it = self.list.item(i)
            if i == 0 and it.data(ROLE_BRANCH):
                it.setData(ROLE_BRANCH, False)   # 先頭に来た枝番は外す
            it.setData(ROLE_LABEL, plan[i]["evidence_number"] if plan else "—")
        self.summary_error.setText(self._plan_error)
        self.summary_error.setVisible(bool(self._plan_error))
        has = bool(entries)
        self.order_action.setEnabled(has)
        for b in (self.up_button, self.down_button, self.branch_button, self.unbranch_button,
                  self.rotate_button, self.remove_button):
            b.setEnabled(has)
        self.list.viewport().update()
        self._update_preview()
        self.refresh()

    def _on_print_toggled(self, on: bool) -> None:
        self.font_size.setEnabled(on)
        self.color_combo.setEnabled(on)
        self._update_preview()

    def _on_selection(self) -> None:
        self._update_preview()

    def _update_preview(self) -> None:
        rows = self._selected_rows()
        row = rows[0] if rows else self.list.currentRow()
        it = self.list.item(row) if row >= 0 else None
        if it is None:
            self.preview.clear()
            self.preview.setText("ファイルを選ぶと\n1ページ目を表示します")
            self.preview_caption.setText("")
            return
        path = it.data(ROLE_PATH)
        rotate = int(it.data(ROLE_ROTATE) or 0)
        label = it.data(ROLE_LABEL) or ""
        try:
            pm = render_preview(path, rotate, label if self.print_check.isChecked() else "",
                                self.font_size.value(), self.color_combo.currentText())
        except Exception:  # noqa: BLE001 — 読めないPDF（書き出し時にも個別に報告される）
            self.preview.clear()
            self.preview.setText("このPDFは表示できません")
        else:
            self.preview.setPixmap(pm)
        cap = Path(path).name + (f"（右に{rotate}°回して書き出し）" if rotate else "")
        self.preview_caption.setText(cap)

    # --- 実行 ---
    def can_run(self) -> bool:
        return self.list.count() > 0 and not getattr(self, "_plan_error", "")

    def run(self) -> None:
        try:
            plan = self.current_plan()
        except ValueError as exc:
            self.show_error(str(exc))
            return
        base = str(Path(plan[0]["src_path"]).parent)
        job = Job(stamp.execute_stamps, plan, base,
                  font_size=self.font_size.value(),
                  font_color=COLORS[self.color_combo.currentText()],
                  do_print=self.print_check.isChecked(),
                  with_progress=True)
        self.start_job(job, self._done)

    def _done(self, res: dict) -> None:
        ok, failed = len(res["files"]), res["failed"]
        verb = "番号を付けました" if self.print_check.isChecked() else "ファイル名を番号にそろえました（印字なし）"
        self.show_result(f"{ok}件に{verb}。出力先：{res['output_dir']}",
                         res["output_dir"] if ok else None)
        if failed:
            lines = [f"・{f['src']}：{f['error']}" for f in failed[:MAX_ERRORS_SHOWN]]
            if len(failed) > MAX_ERRORS_SHOWN:
                lines.append(f"…ほか{len(failed) - MAX_ERRORS_SHOWN}件")
            self.show_error(f"{len(failed)}件は書き出せませんでした：\n" + "\n".join(lines))


def render_preview(path: str, rotate: int, label: str, font_size: int, color: str) -> QPixmap:
    """1ページ目の縮小表示に、番号の入る位置を重ねる（目安。実際の刻印は core/stamp.py）。"""
    gen = split.iter_thumbnails(path, PREVIEW_WIDTH)
    try:
        _i, w, h, stride, data = next(gen)
    finally:
        gen.close()   # 2ページ目以降は描かずにPDFを閉じる
    page_w_pt = split.inspect_pdf(path)[0][0]
    zoom = w / page_w_pt if page_w_pt else 1.0
    img = QImage(data, w, h, stride, QImage.Format.Format_RGB888).copy()
    pm = QPixmap.fromImage(img)
    if rotate:
        pm = pm.transformed(QTransform().rotate(rotate))
    if pm.width() > PREVIEW_WIDTH:
        pm = pm.scaledToWidth(PREVIEW_WIDTH, Qt.TransformationMode.SmoothTransformation)
        zoom *= PREVIEW_WIDTH / (h if rotate in (90, 270) else w)
    if label:
        p = QPainter(pm)
        f = QFont()
        f.setPixelSize(max(6, round(font_size * zoom)))
        f.setBold(True)
        p.setFont(f)
        rgb = [int(c * 255) for c in COLORS[color]]
        p.setPen(QColor(*rgb))
        tw = QFontMetricsF(f).horizontalAdvance(label)
        # core/stamp.py の stamp_evidence_number と同じ余白（右25pt・上14pt＋文字の大きさ）
        x = pm.width() - 25 * zoom - tw
        y = (14 + font_size) * zoom
        p.drawText(int(x), int(y), label)
        p.end()
    return pm
