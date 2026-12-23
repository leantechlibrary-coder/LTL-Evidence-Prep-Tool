"""証拠一覧の表示（番号・ファイル名・状態を1行に描き、ドラッグで並べ替えられる）。"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QItemSelectionModel, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter
from PyQt6.QtWidgets import QAbstractItemView, QListWidget, QListWidgetItem, QStyle, QStyledItemDelegate

from ..core.evidence_set import STATE_PLAIN, Entry
from . import theme

ROLE_PATH = Qt.ItemDataRole.UserRole + 1
ROLE_BRANCH = Qt.ItemDataRole.UserRole + 2
ROLE_ROTATE = Qt.ItemDataRole.UserRole + 3
ROLE_LABEL = Qt.ItemDataRole.UserRole + 4    # 刻印する番号（表示用）
ROLE_ID = Qt.ItemDataRole.UserRole + 5       # 証拠一覧の id
ROLE_INFO = Qt.ItemDataRole.UserRole + 6     # 右に出す情報（ページ数・状態）
ROLE_WARN = Qt.ItemDataRole.UserRole + 7     # 赤で出す注意（描きかけ・ファイル名の号証の食い違い）

NUMBER_COL_WIDTH = 150
INFO_COL_WIDTH = 250
EMPTY_TEXT = ("証拠のPDFが入ったフォルダか、PDFファイルを、ここにドラッグします\n"
              "（「フォルダを追加」「ファイルを追加」でも入れられます）。\n\n"
              "スキャンした束もそのまま入れて、選んで「分割する」で証拠ごとに分けます。")


class _RowDelegate(QStyledItemDelegate):
    """1行を「番号｜ファイル名｜回転」の形で描く。"""

    def sizeHint(self, option, index):  # noqa: N802
        return QSize(0, int(option.fontMetrics.height() * 1.9))

    def paint(self, p: QPainter, option, index):
        p.save()
        r = option.rect
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        p.fillRect(r, QColor(theme.SELECTED_ROW if selected else theme.PANEL))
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
        info_w = min(INFO_COL_WIDTH, max(0, r.width() - NUMBER_COL_WIDTH - rot_w - 120))
        name_rect = QRect(r.left() + NUMBER_COL_WIDTH, r.top(),
                          r.width() - NUMBER_COL_WIDTH - rot_w - info_w - 12, r.height())
        name = Path(index.data(ROLE_PATH) or "").name
        p.drawText(name_rect, Qt.AlignmentFlag.AlignVCenter,
                   option.fontMetrics.elidedText(name, Qt.TextElideMode.ElideMiddle, name_rect.width()))
        warn = index.data(ROLE_WARN) or ""
        info = warn or index.data(ROLE_INFO) or ""
        if info and info_w > 40:
            p.setPen(QColor(theme.ERROR if warn else theme.SUBTEXT))
            info_rect = QRect(r.right() - rot_w - info_w - 4, r.top(), info_w, r.height())
            p.drawText(info_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                       option.fontMetrics.elidedText(info, Qt.TextElideMode.ElideRight, info_w))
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

    def ids(self) -> list[int]:
        return [self.item(i).data(ROLE_ID) for i in range(self.count())]

    def show_entries(self, entries: list[Entry]) -> None:
        """証拠一覧の中身で行を作り直す。選んでいた行は id で選び直す。"""
        selected = set(self.selected_ids())
        current = self.currentItem().data(ROLE_ID) if self.currentItem() else None
        self.clear()
        for e in entries:
            it = QListWidgetItem()
            it.setData(ROLE_ID, e.id)
            it.setData(ROLE_PATH, e.current)
            it.setData(ROLE_BRANCH, e.branch)
            it.setData(ROLE_ROTATE, e.rotate)
            it.setData(ROLE_INFO, f"{e.pages}ページ" + ("" if e.state == STATE_PLAIN else f"・{e.state}"))
            tip = [e.current]
            if e.redacted:
                tip.append(f"墨消し前：{e.origin}")
            if e.split_from:
                tip.append(f"分割の元：{Path(e.split_from.source.current).name}")
            it.setToolTip("\n".join(tip))
            self.addItem(it)
            if e.id in selected:
                it.setSelected(True)
            if e.id == current:
                self.setCurrentItem(it, QItemSelectionModel.SelectionFlag.NoUpdate)

    def selected_rows(self) -> list[int]:
        return sorted(self.row(it) for it in self.selectedItems())

    def selected_ids(self) -> list[int]:
        return [self.item(r).data(ROLE_ID) for r in self.selected_rows()]

    def select_ids(self, ids) -> None:
        """id の行を選び、最初の行が見えるようにする。"""
        self.clearSelection()
        rows = [i for i, x in enumerate(self.ids()) if x in set(ids)]
        for r in rows:
            self.item(r).setSelected(True)
        if rows:
            self.setCurrentItem(self.item(rows[0]), QItemSelectionModel.SelectionFlag.NoUpdate)
            self.scrollToItem(self.item(rows[0]))

    def paintEvent(self, e):  # noqa: N802
        super().paintEvent(e)
        if self.count() == 0:   # 空のときは、何をすればよいかを出す（レビュー N9）
            p = QPainter(self.viewport())
            p.setPen(QColor(theme.SUBTEXT))
            p.drawText(self.viewport().rect().adjusted(16, 16, -16, -16),
                       Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, EMPTY_TEXT)
            p.end()
