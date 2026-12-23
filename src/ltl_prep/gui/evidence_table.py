"""証拠説明書の表。行の出し入れ・黄色の印（確かめてほしい欄）・枝番の行をまとめる／分ける。

表だけで閉じている処理をここに置き、読み取り・書き出し・証拠一覧との結び付けは
pages/schedule.py が受け持つ。
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from PyQt6.QtCore import QEvent, QRect, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QHeaderView, QPlainTextEdit, QStyledItemDelegate, QTableWidget, QTableWidgetItem,
)

from ..core import schedule
from ..core.schedule import EvidenceItem
from . import theme
from .settings_store import TABLE_FONT_MAX, TABLE_FONT_MIN
from .widgets import and_more

# 表の列（キー, 見出し, 編集できるか）
COLUMNS = (
    ("evidence_number", "号証", False),
    ("title", "標目", True),
    ("form", "原本・写し", True),
    ("date", "作成年月日", True),
    ("author", "作成者", True),
    ("purpose", "立証趣旨", True),
    ("remark", "備考", True),
    ("file", "ファイル", False),
)
COL = {key: i for i, (key, _h, _e) in enumerate(COLUMNS)}
COLUMN_WIDTHS = (80, 170, 80, 95, 130, 240, 110, 110)
ROW_HEIGHT = 56
AI_KEYS = ("title", "date", "author", "purpose")
EDIT_KEYS = ("title", "form", "date", "author", "purpose", "remark")
ROLE_GUESS = Qt.ItemDataRole.UserRole + 1   # 確かめてほしい欄（黄色）
ROLE_ROW = Qt.ItemDataRole.UserRole + 2     # 号証の欄に持たせる、行の来歴（RowInfo）

GUESS_TIP = "PCの中で推定した下書きです。PDFと見比べて確かめてください（直すと色は消えます）。"
DIFFER_TIP = "まとめた枝番で中身が違っていた欄です（先頭の枝番の中身、日付は最初～最後にしました）。確かめてください。"
COPIED_TIP = "まとめた行で入れた中身を写しました。この枝番に合っているか確かめてください。"
FORM_TIP = ("空のまま（既定）なら、電磁的記録として出す扱いになります（新法の書式）。"
            "紙の原本を出す・写ししかないときだけ「原本」「写し」を選ぶと、標目の後ろに半角スペースを空けて書きます"
            "（備考の「紙を電子化」は書きません）。")


@dataclass
class Row:
    """1行の中身と、黄色の欄。"""
    item: EvidenceItem
    guess: set[str] = field(default_factory=set)
    entry_id: int | None = None                      # 証拠一覧の id（番号付与から来た行）。まとめた行は先頭の枝番の id
    parts: list["Row"] = field(default_factory=list)  # まとめた行：まとめる前の行
    merged: dict[str, str] = field(default_factory=dict)   # まとめた直後の中身（分けるときに、その後で直した欄だけを写す）


@dataclass(frozen=True)
class RowInfo:
    """表の欄に出ない、行の来歴。"""
    path: str
    entry_id: int | None
    parts: tuple[Row, ...]
    merged: dict[str, str]


def with_values(item: EvidenceItem, source: EvidenceItem) -> EvidenceItem:
    """item の号証・PDFのまま、手で入れる欄だけ source の中身にしたもの。"""
    return replace(item, **{k: getattr(source, k) for k in EDIT_KEYS})


def split_part(row: Row, part: Row) -> tuple[Row, int]:
    """まとめた行 row を分けるときの、枝番 part の行と、写した欄の数（レビュー M5）。

    まとめた後で直していない欄は、まとめる前のその枝番の中身に戻す。直した欄はその中身を写して黄色にする。
    作成年月日が「最初～最後」の範囲のままなら、各枝番の日付に戻す。
    """
    copied: dict[str, str] = {}
    for k in EDIT_KEYS:
        now = getattr(row.item, k) or ""
        if now in (row.merged.get(k) or "", getattr(part.item, k) or ""):
            continue
        if k == "date" and any(c in now for c in ("～", "~", "〜")):
            continue
        copied[k] = now
    return replace(part, item=replace(part.item, **copied), guess=part.guess | set(copied)), len(copied)


class FormDelegate(QStyledItemDelegate):
    """「原本・写し」の欄は選ぶだけ（空・原本・写し）。"""

    def createEditor(self, parent, option, index):  # noqa: N802
        box = QComboBox(parent)
        for f in schedule.FORMS:
            box.addItem(f or "（なし）", f)
        return box

    def setEditorData(self, editor, index):  # noqa: N802
        i = editor.findData(index.data() or "")
        editor.setCurrentIndex(max(i, 0))

    def setModelData(self, editor, model, index):  # noqa: N802
        model.setData(index, editor.currentData())


class WideTextDelegate(QStyledItemDelegate):
    """文字の欄は、欄より広い入力欄で書く（折り返して全体が見える。Enter で決定、Esc でやめる）。"""

    MIN_W, LINES = 320, 4

    def createEditor(self, parent, option, index):  # noqa: N802
        ed = QPlainTextEdit(parent)
        ed.setTabChangesFocus(True)
        ed.setFrameShape(QPlainTextEdit.Shape.Box)
        ed.installEventFilter(self)
        return ed

    def setEditorData(self, editor, index):  # noqa: N802
        editor.setPlainText(index.data() or "")
        editor.moveCursor(editor.textCursor().MoveOperation.End)

    def setModelData(self, editor, model, index):  # noqa: N802
        model.setData(index, " ".join(editor.toPlainText().split()))   # 改行は入れない（Excelの1つの欄）

    def updateEditorGeometry(self, editor, option, index):  # noqa: N802
        r = QRect(option.rect)
        lh = editor.fontMetrics().lineSpacing()
        r.setWidth(max(r.width(), self.MIN_W))
        r.setHeight(max(r.height(), lh * self.LINES + 12))
        vp = editor.parentWidget().rect()   # 表の外にはみ出さない
        if r.right() > vp.right():
            r.moveRight(vp.right())
        if r.bottom() > vp.bottom():
            r.moveBottom(vp.bottom())
        r.moveLeft(max(r.left(), 0))
        r.moveTop(max(r.top(), 0))
        editor.setGeometry(r)

    def eventFilter(self, obj, ev):  # noqa: N802
        if ev.type() == QEvent.Type.KeyPress and ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.commitData.emit(obj)
            self.closeEditor.emit(obj, QStyledItemDelegate.EndEditHint.NoHint)
            return True
        return super().eventFilter(obj, ev)


class EvidenceTable(QTableWidget):
    edited = pyqtSignal()            # 中身が変わった（読み込み中は出さない）
    zoom_requested = pyqtSignal(int)  # Ctrl＋ホイール（+1 / -1）

    def __init__(self, parent=None):
        super().__init__(0, len(COLUMNS), parent)
        self._loading = False
        self._filling = False
        self.setHorizontalHeaderLabels([h for _k, h, _e in COLUMNS])
        self.verticalHeader().setVisible(False)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setWordWrap(True)
        for i, w in enumerate(COLUMN_WIDTHS):
            self.setColumnWidth(i, w)
        self.setItemDelegateForColumn(COL["form"], FormDelegate(self))
        wide = WideTextDelegate(self)
        for k in EDIT_KEYS:
            if k != "form":
                self.setItemDelegateForColumn(COL[k], wide)
        self._base_pt = self.font().pointSize() if self.font().pointSize() > 0 else theme.FONT_POINT_SIZE
        self.horizontalHeaderItem(COL["form"]).setToolTip(FORM_TIP)
        self.horizontalHeader().setSectionResizeMode(COL["purpose"], QHeaderView.ResizeMode.Stretch)
        self.horizontalHeader().setMinimumSectionSize(60)
        self.itemChanged.connect(self._on_item_changed)

    # --- 状態 ---
    @contextmanager
    def loading(self):
        """行を入れ替える間。変わっても edited を出さない。"""
        self._loading = True
        try:
            yield
        finally:
            self._loading = False

    @contextmanager
    def filling(self):
        """読み取った中身を入れる間。人が直したとはみなさない（黄色を消さない）。"""
        self._filling = True
        try:
            yield
        finally:
            self._filling = False

    def set_editable(self, on: bool) -> None:
        t = QAbstractItemView.EditTrigger
        self.setEditTriggers(t.DoubleClicked | t.EditKeyPressed | t.AnyKeyPressed if on else t.NoEditTriggers)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        self.edited.emit()
        self.resizeRowToContents(item.row())
        if not self._filling and item.data(ROLE_GUESS):
            self._unmark(item)   # 人が直した（確かめた）欄は色を消す
        if item.column() == COL["form"]:
            self._drop_paper_remark(item.row())

    def _drop_paper_remark(self, r: int) -> None:
        """原本・写しを選んだ行は、備考の「紙を電子化」を消す（電磁的記録として出さないため）。"""
        cur = self.cell(r, "remark")
        new = schedule.remark_for_form(cur, self.cell(r, "form"))
        if new != cur:
            self.set_cell(r, "remark", new)

    # --- 文字の大きさ ---
    def font_pt(self) -> int:
        return self.font().pointSize() or self._base_pt

    def set_font_pt(self, pt: int) -> None:
        pt = max(TABLE_FONT_MIN, min(int(pt), TABLE_FONT_MAX))
        f = self.font()
        f.setPointSize(pt)
        self.setFont(f)
        ratio = pt / self._base_pt   # 列の幅も文字に合わせて広げる（立証趣旨は残りの幅いっぱい）
        for i, w in enumerate(COLUMN_WIDTHS):
            if i != COL["purpose"]:
                self.setColumnWidth(i, round(w * ratio))
        self.resizeRowsToContents()

    def wheelEvent(self, e):  # noqa: N802
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom_requested.emit(1 if e.angleDelta().y() > 0 else -1)
            e.accept()
        else:
            super().wheelEvent(e)

    # --- 欄の読み書き ---
    def info(self, r: int) -> RowInfo | None:
        """行の来歴。行がない・まだ入れている途中なら None。"""
        head = self.item(r, COL["evidence_number"])
        return head.data(ROLE_ROW) if head is not None else None

    def path(self, r: int) -> str:
        info = self.info(r)
        return info.path if info is not None else ""

    def cell(self, r: int, key: str) -> str:
        return self.item(r, COL[key]).text()

    def set_cell(self, r: int, key: str, value: str) -> None:
        self.item(r, COL[key]).setText(value)

    def rows_by_path(self) -> dict[str, int]:
        """今の表の、PDFのパス→行番号。読み取りの結果は開始時の行番号ではなくパスで戻す。"""
        return {self.path(r): r for r in range(self.rowCount())}

    def selected_rows(self) -> list[int]:
        return sorted({i.row() for i in self.selectionModel().selectedRows()})

    # --- 黄色の印 ---
    def mark_guess(self, r: int, key: str, tip: str = GUESS_TIP) -> None:
        self._mark(self.item(r, COL[key]), tip)

    @staticmethod
    def _mark(item: QTableWidgetItem, tip: str) -> None:
        item.setData(ROLE_GUESS, True)
        item.setBackground(QBrush(QColor(theme.NOTE_BG)))
        item.setToolTip(tip)

    def unmark_guess(self, r: int, key: str) -> None:
        self._unmark(self.item(r, COL[key]))

    def set_tip(self, r: int, key: str, tip: str) -> None:
        self.item(r, COL[key]).setToolTip(tip)

    @staticmethod
    def _unmark(item: QTableWidgetItem) -> None:
        item.setData(ROLE_GUESS, None)
        item.setData(Qt.ItemDataRole.BackgroundRole, None)
        item.setToolTip("")

    def guessed(self, r: int) -> set[str]:
        return {k for k in EDIT_KEYS if self.item(r, COL[k]).data(ROLE_GUESS)}

    def fillable(self, r: int, key: str) -> bool:
        """読み取りで入れてよい欄：空の欄か、黄色のまま（読み取った下書きで、まだ人が触っていない）の欄。"""
        return not self.cell(r, key).strip() or bool(self.item(r, COL[key]).data(ROLE_GUESS))

    def mark_number_changed(self, r: int, before: str) -> None:
        head = self.item(r, COL["evidence_number"])
        head.setBackground(QBrush(QColor(theme.NOTE_BG)))
        head.setToolTip(f"番号が変わりました（{before}→{head.text()}）。内容が合っているか確かめてください。")

    # --- 行の出し入れ ---
    def row_data(self, r: int) -> Row:
        """r 行目を、書き出す前の形（整える前）で取り出す。"""
        info = self.info(r)
        item = EvidenceItem(path=info.path, evidence_number=self.cell(r, "evidence_number"),
                            parts=[p.item for p in info.parts], **{k: self.cell(r, k) for k in EDIT_KEYS})
        return Row(item, self.guessed(r), info.entry_id, list(info.parts), info.merged)

    def insert(self, r: int, row: Row, guess_tip: str = GUESS_TIP) -> None:
        """r 行目に行を入れる。"""
        self.insertRow(r)
        paths = [p.item.path for p in row.parts] or [row.item.path]
        values = {k: getattr(row.item, k) for k in ("evidence_number", *EDIT_KEYS)}
        values["file"] = Path(paths[0]).name + and_more(len(paths), 1, " ")
        for key, _h, editable in COLUMNS:
            cell = QTableWidgetItem(values[key])
            if not editable:
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if key == "evidence_number":
                merged = (row.merged or {k: values[k] for k in EDIT_KEYS}) if row.parts else {}
                cell.setData(ROLE_ROW, RowInfo(paths[0], row.entry_id, tuple(row.parts), merged))
                cell.setToolTip("\n".join(paths))
            elif key == "file" and len(paths) > 1:
                cell.setToolTip("\n".join(Path(p).name for p in paths))
            self.setItem(r, COL[key], cell)
            if key in row.guess:
                self._mark(cell, guess_tip)
        self.setRowHeight(r, ROW_HEIGHT)

    def append(self, row: Row, guess_tip: str = GUESS_TIP) -> int:
        r = self.rowCount()
        self.insert(r, row, guess_tip)
        return r

    # --- 枝番をまとめる・分ける ---
    def merge_rows(self, rows: list[int]) -> tuple[str, bool]:
        """枝番の行を先頭の行の位置にまとめる。戻り値は（まとめた号証, 中身が違った欄があったか）。

        まとめられない行なら ValueError（理由は利用者に見せてよい文）。
        """
        data = [self.row_data(r) for r in rows]
        merged, differ = schedule.merge_branches([d.item for d in data])
        by_path = {d.item.path: d for d in data}
        parts = [by_path[p.path] for p in merged.parts]
        # 確かめていない欄は、まとめても黄色のまま
        guess = differ | {k for p in parts for k in p.guess if getattr(merged, k)}
        with self.loading():
            for r in sorted(rows, reverse=True):
                self.removeRow(r)
            self.insert(rows[0], Row(merged, guess, data[0].entry_id, parts), DIFFER_TIP)
        self.edited.emit()
        self.selectRow(rows[0])
        return merged.evidence_number, bool(differ)

    def split_rows(self, rows: list[int]) -> int:
        """まとめた行を、まとめる前の行に戻す。写して黄色にした欄の数を返す。"""
        copied = 0
        with self.loading():
            for r in sorted(rows, reverse=True):
                row = self.row_data(r)
                self.removeRow(r)
                for i, part in enumerate(row.parts):
                    new, n = split_part(row, part)
                    copied += n
                    self.insert(r + i, new, COPIED_TIP)
        self.edited.emit()
        return copied
