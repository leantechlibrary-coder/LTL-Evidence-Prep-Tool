"""証拠番号付与の画面（起動時に開く。証拠一覧を持つ）。

証拠一覧（core/evidence_set.py）を表示し、並び順で番号を振る（移植元 pdf_evidence_marker.py の操作を引き継ぐ）。
  - フォルダ・ファイルを足す（ドラッグでも）。同じPDFは二重に入れない
  - ドラッグか「↑」「↓」で並べ替え、「枝番にする」で直前のファイルと同じ番号の枝番に
  - 「↻ 右90°」で向きを直す（保存時に反映。元ファイルは変えない）
  - 「分割する」「墨消しする」で、選んだ1件を寄り道の画面で作業し、結果は元の位置に戻る
番号を付けたら一覧に鍵をかけ、実行ボタンは「番号付与を解除」になる。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QItemSelectionModel, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPixmap, QTransform
from PyQt6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFrame,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QRadioButton, QSpinBox, QStyle, QStyledItemDelegate, QVBoxLayout,
)

from ...core import evidence_set as es
from ...core import safepath, split, stamp
from .. import theme
from ..widgets import NoteBox, error_label, local_paths, sub_label
from ..worker import Job
from .base import Page

ROLE_PATH = Qt.ItemDataRole.UserRole + 1
ROLE_BRANCH = Qt.ItemDataRole.UserRole + 2
ROLE_ROTATE = Qt.ItemDataRole.UserRole + 3
ROLE_LABEL = Qt.ItemDataRole.UserRole + 4    # 刻印する番号（表示用）
ROLE_ID = Qt.ItemDataRole.UserRole + 5       # 証拠一覧の id
ROLE_INFO = Qt.ItemDataRole.UserRole + 6     # 右に出す情報（ページ数・状態）
ROLE_WARN = Qt.ItemDataRole.UserRole + 7     # 赤で出す注意（描きかけ・ファイル名の号証の食い違い）

COLORS = {"赤": (1, 0, 0), "黒": (0, 0, 0), "青": (0, 0, 1)}
STYLES = {"001（例：甲001）": "num3", "第1号証（例：甲第1号証）": "gou"}
NUMBER_COL_WIDTH = 150
INFO_COL_WIDTH = 250
PREVIEW_WIDTH = 220
MAX_ERRORS_SHOWN = 10
MAX_CHANGES_SHOWN = 5
EMPTY_TEXT = ("証拠のPDFが入ったフォルダか、PDFファイルを、ここにドラッグします\n"
              "（「フォルダを追加」「ファイルを追加」でも入れられます）。\n\n"
              "スキャンした束もそのまま入れて、選んで「分割する」で証拠ごとに分けます。")
LOCK_TIP = "番号を付けた後は変えられません。直すときは、右下の「番号付与を解除」を押してください。"


def describe_changes(changes: list[tuple[str, str]]) -> str:
    """番号が変わった証拠の一覧（甲005→甲009 …）。"""
    shown = "、".join(f"{a}→{b}" for a, b in changes[:MAX_CHANGES_SHOWN])
    more = f" ほか{len(changes) - MAX_CHANGES_SHOWN}件" if len(changes) > MAX_CHANGES_SHOWN else ""
    return f"番号が変わった証拠：{len(changes)}件（{shown}{more}）"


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

    def paintEvent(self, e):  # noqa: N802
        super().paintEvent(e)
        if self.count() == 0:   # 空のときは、何をすればよいかを出す（レビュー N9）
            p = QPainter(self.viewport())
            p.setPen(QColor(theme.SUBTEXT))
            p.drawText(self.viewport().rect().adjusted(16, 16, -16, -16),
                       Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, EMPTY_TEXT)
            p.end()


class StampPage(Page):
    TITLE = "証拠番号付与"
    LEAD = ("各PDFの1ページ目の右上に「甲001」などの番号を入れます。束のPDFは、ここから分割・墨消しできます。"
            "元のPDFは変更せず、作業フォルダに書き出します。")
    RUN_LABEL = "番号を付ける"
    NEXT_LABEL = "証拠説明書へ進む"
    BODY_EXPANDS = True

    open_detour = pyqtSignal(str, int, object)   # ("split" / "redact", 証拠一覧の id, 分割のやり直しの番号)
    lock_changed = pyqtSignal()

    # --- 組み立て ---
    def build_body(self) -> None:
        self.setAcceptDrops(True)
        self.evidence: es.EvidenceSet = self.context.setdefault("evidence", es.EvidenceSet())
        self._syncing = False
        self._number_changes = ""
        self._plan_error = ""

        top = QHBoxLayout()
        self.add_folder_button = QPushButton("フォルダを追加")
        self.add_folder_button.clicked.connect(self._add_folder)
        self.add_button = QPushButton("ファイルを追加")
        self.add_button.clicked.connect(self._add_files)
        top.addWidget(self.add_button)          # よく使う「ファイルを追加」を先に（Opu 2026-12-10）
        top.addWidget(self.add_folder_button)
        self.count_label = sub_label()
        top.addWidget(self.count_label, 1)
        self.body.addLayout(top)

        # 一覧の状態（鍵・番号付けの後の変更・番号のずれ）。何もなければ隠す
        self.banner = NoteBox("")
        self.banner.hide()
        self.body.addWidget(self.banner)

        mid = QHBoxLayout()
        self.list = EvidenceList()
        self.list.reordered.connect(self._on_reordered)
        self.list.itemSelectionChanged.connect(self._on_selection)
        self.list.setToolTip("上から順に番号を振ります。ドラッグで並べ替えられます。")
        mid.addWidget(self.list, 3)

        buttons = QVBoxLayout()
        buttons.setSpacing(4)
        self.up_button = QPushButton("↑ 上へ")
        self.down_button = QPushButton("↓ 下へ")
        self.branch_button = QPushButton("枝番にする")
        self.branch_button.setToolTip("選んだファイルを、直前のファイルと同じ番号の枝番にします。")
        self.unbranch_button = QPushButton("枝番を解除")
        self.rotate_button = QPushButton("↻ 右90°")
        self.rotate_button.setToolTip("選んだファイルを右に90度回します。4回で元に戻ります。\n"
                                      "回転は書き出すときに反映し、元のファイルは変更しません。")
        self.remove_button = QPushButton("一覧から外す")
        self.remove_button.setToolTip("一覧から外すだけで、ファイルは削除しません。")
        self.split_button = QPushButton("分割する")
        self.split_button.setToolTip("選んだ1件（スキャンした束など）を、証拠ごとのPDFに分けます。")
        self.redact_button = QPushButton("墨消しする")
        self.redact_button.setToolTip("選んだ1件の、見せたくない部分を黒く塗りつぶします。")
        for b, fn in ((self.up_button, lambda: self._move(-1)),
                      (self.down_button, lambda: self._move(1)),
                      (self.branch_button, lambda: self._set_branch(True)),
                      (self.unbranch_button, lambda: self._set_branch(False)),
                      (self.rotate_button, self._rotate),
                      (self.remove_button, self._remove)):
            b.clicked.connect(fn)
            buttons.addWidget(b)
        # 分割・墨消しは別の画面へ寄り道する機能。線で区切り、薄い青で、あることが分かるようにする
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setObjectName("detourLine")
        line.setStyleSheet(f"color: {theme.BORDER};")
        buttons.addSpacing(6)
        buttons.addWidget(line)
        buttons.addSpacing(6)
        for b in (self.split_button, self.redact_button):
            b.setProperty("role", "detour")
        self.split_button.clicked.connect(lambda: self._detour("split"))
        self.redact_button.clicked.connect(lambda: self._detour("redact"))
        buttons.addWidget(self.split_button)
        buttons.addWidget(self.redact_button)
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

        self.settings_box = self._build_settings()
        self.body.addWidget(self.settings_box)
        warn_row = QHBoxLayout()
        self.summary_error = error_label()
        self.summary_error.hide()
        warn_row.addWidget(self.summary_error, 1)
        self.start_fix_button = QPushButton()
        self.start_fix_button.hide()
        self.start_fix_button.clicked.connect(self._apply_start_from_names)
        warn_row.addWidget(self.start_fix_button)
        self.body.addLayout(warn_row)

        self.evidence.on_change(self._sync_from_set)
        self._sync_from_set()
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
        self.kind_other.toggled.connect(lambda on: self.other_prefix.setEnabled(on and not self.evidence.locked))
        self.other_prefix.textChanged.connect(lambda _t: self._renumber())
        self.start_number.valueChanged.connect(lambda _v: self._renumber())
        self.style_combo.currentIndexChanged.connect(lambda _i: self._renumber())
        self.print_check.toggled.connect(self._on_print_toggled)
        self.font_size.valueChanged.connect(lambda _v: self._update_preview())
        self.color_combo.currentIndexChanged.connect(lambda _i: self._update_preview())
        return box

    # --- 一覧の表示（証拠一覧から描く） ---
    def _sync_from_set(self) -> None:
        """証拠一覧の中身で表示を作り直す。選んでいた行は id で選び直す。"""
        if self._syncing:
            return
        self._syncing = True
        try:
            selected = {it.data(ROLE_ID) for it in self.list.selectedItems()}
            current = self.list.currentItem().data(ROLE_ID) if self.list.currentItem() else None
            self.list.clear()
            for e in self.evidence.entries:
                it = QListWidgetItem()
                it.setData(ROLE_ID, e.id)
                it.setData(ROLE_PATH, e.current)
                it.setData(ROLE_BRANCH, e.branch)
                it.setData(ROLE_ROTATE, e.rotate)
                info = f"{e.pages}ページ" + ("" if e.state == es.STATE_PLAIN else f"・{e.state}")
                it.setData(ROLE_INFO, info)
                tip = [e.current]
                if e.redacted:
                    tip.append(f"墨消し前：{e.origin}")
                if e.split_from:
                    tip.append(f"分割の元：{Path(e.split_from.source.current).name}")
                it.setToolTip("\n".join(tip))
                self.list.addItem(it)
                if e.id in selected:
                    it.setSelected(True)
                if e.id == current:
                    self.list.setCurrentItem(it, QItemSelectionModel.SelectionFlag.NoUpdate)
        finally:
            self._syncing = False
        self._renumber()
        self._apply_lock()

    def _on_reordered(self) -> None:
        if self._syncing:
            return
        try:
            self.evidence.reorder(self.list.ids())
        except es.LockedError:
            self._sync_from_set()

    def _apply_lock(self) -> None:
        """番号を付けた後は、一覧と設定を変えられないようにする（解除で戻す）。"""
        self._update_banner()
        self.refresh()

    def _update_controls(self) -> None:
        locked = self.evidence.locked
        busy = self.runner is not None and self.runner.busy
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop if locked or busy
                                  else QAbstractItemView.DragDropMode.InternalMove)
        has = self.list.count() > 0
        sel = len(self.list.selectedItems())
        for b in (self.up_button, self.down_button, self.branch_button, self.unbranch_button,
                  self.rotate_button, self.remove_button):
            b.setEnabled(has and not locked and not busy)
        for b in (self.split_button, self.redact_button):
            b.setEnabled(sel == 1 and not locked and not busy)
        for b in (self.add_folder_button, self.add_button):
            b.setEnabled(not locked and not busy)
        self.settings_box.setEnabled(not locked and not busy)
        for b in (self.up_button, self.down_button, self.branch_button, self.unbranch_button,
                  self.rotate_button, self.remove_button, self.split_button, self.redact_button,
                  self.add_folder_button, self.add_button):
            if locked:
                b.setToolTip(LOCK_TIP)
        if not locked:
            self.split_button.setToolTip("選んだ1件（スキャンした束など）を、証拠ごとのPDFに分けます。")
            self.redact_button.setToolTip("選んだ1件の、見せたくない部分を黒く塗りつぶします。")
            self.remove_button.setToolTip("一覧から外すだけで、ファイルは削除しません。")
            self.branch_button.setToolTip("選んだファイルを、直前のファイルと同じ番号の枝番にします。")
            for b in (self.up_button, self.down_button, self.unbranch_button, self.add_folder_button,
                      self.add_button):
                b.setToolTip("")
            self.rotate_button.setToolTip("選んだファイルを右に90度回します。4回で元に戻ります。\n"
                                          "回転は書き出すときに反映し、元のファイルは変更しません。")
        self.run_button.setText("番号付与を解除" if locked else self.RUN_LABEL)

    def _update_banner(self) -> None:
        lines = []
        st = self.evidence.stamp
        if self.evidence.locked and st is not None:
            nums = [st.numbers[i] for i in self.evidence.ids() if i in st.numbers]
            rng = f"（{nums[0]}〜{nums[-1]}）" if len(nums) > 1 else (f"（{nums[0]}）" if nums else "")
            lines.append(f"番号を付けました{rng}。直すときは「番号付与を解除」を押してください。")
        elif self.evidence.is_stale():
            lines.append("番号付与を解除しています。番号を付け直すまで、証拠説明書と提出用は書き出せません。")
        drafts = self.evidence.drafts()
        if drafts:
            lines.append(f"書き出していない作業が{len(drafts)}件あります（赤い文字の行）。")
        if self._number_changes:
            lines.append(self._number_changes)
        self.banner.set_text("\n".join(lines))
        self.banner.setVisible(bool(lines))

    # --- 入力 ---
    def _add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "フォルダを選択", str(Path.home()))
        if folder:
            self.add_folder(folder)

    def add_folder(self, folder: str) -> None:
        try:
            rep = self.evidence.add_folder(folder)
        except (ValueError, OSError, es.LockedError) as exc:
            self.show_error(str(exc))
            return
        if not rep.added and not rep.skipped:
            self.show_error("このフォルダにはPDFがありません。")
            return
        self._report_added(rep)

    def _add_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "PDFを追加", str(Path.home()), "PDF (*.pdf)")
        self.add_files(files)

    def add_files(self, files: list[str]) -> None:
        if not files:
            return
        try:
            rep = self.evidence.add_paths(files)
        except es.LockedError as exc:
            self.show_error(str(exc))
            return
        self._report_added(rep)

    def _report_added(self, rep: es.AddReport) -> None:
        self.clear_messages()
        self._number_changes = ""
        if rep.added:
            self.status_message.emit(f"{len(rep.added)}個のPDFを一覧に入れました。")
            first = self.list.count() - len(rep.added)
            if 0 <= first < self.list.count() and not self.list.selectedItems():
                self.list.setCurrentRow(first)
        lines = []
        if rep.skipped:
            lines += [f"・{n}：{r}" for n, r in rep.skipped[:MAX_ERRORS_SHOWN]]
            if len(rep.skipped) > MAX_ERRORS_SHOWN:
                lines.append(f"…ほか{len(rep.skipped) - MAX_ERRORS_SHOWN}件")
            lines.insert(0, f"{len(rep.skipped)}件は入れていません：")
        if rep.from_workspace:
            lines.append("前回の作業の出力（…_書証準備 の中）から入れました。元の束と両方を入れていないか確かめてください。")
        if lines:
            self.show_error("\n".join(lines))
        self._update_banner()

    def dragEnterEvent(self, e):  # noqa: N802
        paths = local_paths(e.mimeData())
        if (paths and not self.evidence.locked
                and all(Path(p).is_dir() or Path(p).suffix.lower() == ".pdf" for p in paths)):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):  # noqa: N802
        """フォルダはその中のPDFを、PDFはそのまま、一覧の末尾に足す。"""
        paths = local_paths(e.mimeData())
        if self.evidence.locked:
            e.ignore()
            return
        for d in [p for p in paths if Path(p).is_dir()]:
            self.add_folder(d)
        files = [p for p in paths if not Path(p).is_dir()]
        if files:
            self.add_files(files)
        e.acceptProposedAction()

    def accept_input(self, folder: str, schedule_file: str = "") -> None:
        """フォルダを受け取る（今は使わない。一覧に足す入口はこの画面のボタンとドロップ）。"""
        self.add_folder(folder)

    # --- 一覧の操作 ---
    def _selected_rows(self) -> list[int]:
        return sorted(self.list.row(it) for it in self.list.selectedItems())

    def _selected_ids(self) -> list[int]:
        return [self.list.item(r).data(ROLE_ID) for r in self._selected_rows()]

    def _move(self, delta: int) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        if delta < 0 and rows[0] > 0:
            self.list.move_rows(rows, rows[0] - 1)
        elif delta > 0 and rows[-1] < self.list.count() - 1:
            self.list.move_rows(rows, rows[-1] + 2)

    def _set_branch(self, on: bool) -> None:
        self._guarded(lambda: self.evidence.set_branch(self._selected_ids(), on))

    def _rotate(self) -> None:
        ids = self._selected_ids()
        if len(ids) != 1:
            # 複数を一度に回すと、見えないまま向きが変わるので1件ずつに限る（移植元と同じ）
            self.show_error("回転は1件ずつ行ってください。")
            return
        self._guarded(lambda: self.evidence.rotate(ids[0]))

    def _remove(self) -> None:
        ids = self._selected_ids()
        drafts = [e for e in self.evidence.drafts() if e.id in ids]
        if drafts:
            ans = QMessageBox.question(self, self.TITLE, "書き出していない作業がある証拠を外すと、その作業は消えます。外しますか？\n"
                                       + "\n".join(f"・{e.name()}：{e.draft.describe()}" for e in drafts))
            if ans != QMessageBox.StandardButton.Yes:
                return
        self._guarded(lambda: self.evidence.remove(ids))

    def _guarded(self, fn) -> None:
        self._number_changes = ""
        try:
            fn()
        except es.LockedError as exc:
            self.show_error(str(exc))

    def _detour(self, kind: str) -> None:
        ids = self._selected_ids()
        if len(ids) != 1 or self.evidence.locked:
            return
        e = self.evidence.get(ids[0])
        group = None
        if kind == "split" and e.split_from is not None and (e.draft is None or e.draft.kind != es.DRAFT_SPLIT):
            box = QMessageBox(self)
            box.setWindowTitle("PDF分割")
            box.setText(f"{e.name()} は、{Path(e.split_from.source.current).name} を分割してできた証拠です。")
            redo = box.addButton("元の束の分け方をやり直す", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("この1件をさらに分ける", QMessageBox.ButtonRole.AcceptRole)
            cancel = box.addButton("やめる", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(redo)
            box.exec()
            if box.clickedButton() is cancel:
                return
            if box.clickedButton() is redo:
                group = e.split_from.group
        elif kind == "split" and e.draft is not None and e.draft.kind == es.DRAFT_SPLIT:
            group = e.draft.group
        self.open_detour.emit(kind, e.id, group)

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

    def current_numbers(self) -> dict[int, str]:
        """id → 今の並びで付く号証（ファイル名の形。甲001-1 など）。"""
        try:
            plan = self.current_plan() if self.list.count() else []
        except ValueError:
            return {}
        return {i: Path(p["out_name"]).stem for i, p in zip(self.list.ids(), plan)}

    def select_ids(self, ids) -> None:
        """id の行を選ぶ（寄り道から戻ったとき、結果の行を選んでプレビューを出す）。"""
        ids = set(ids)
        self.list.clearSelection()
        first = None
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.data(ROLE_ID) in ids:
                it.setSelected(True)
                first = first or it
        if first is not None:
            self.list.setCurrentItem(first, QItemSelectionModel.SelectionFlag.NoUpdate)
            self.list.scrollToItem(first)
        self._on_selection()

    def note_number_changes(self, before: dict[int, str]) -> None:
        """寄り道や並べ替えの後で、番号が変わった証拠を一覧の上に出す（レビュー N4）。"""
        after = self.current_numbers()
        changes = [(before[i], after[i]) for i in self.list.ids() if i in before and before[i] != after.get(i)]
        self._number_changes = describe_changes(changes) if changes else ""
        self._update_banner()

    def _renumber(self) -> None:
        self._plan_error = ""
        try:
            plan = self.current_plan() if self.list.count() else []
        except ValueError as exc:
            plan = []
            self._plan_error = str(exc)
        mismatch = 0
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setData(ROLE_LABEL, plan[i]["evidence_number"] if plan else "—")
            e = self.evidence.get(it.data(ROLE_ID))
            warn = ""
            if e is not None and e.draft is not None and e.draft.count():
                warn = e.draft.describe()
            elif e is not None and e.name_number and plan and Path(plan[i]["out_name"]).stem != e.name_number:
                warn = f"ファイル名は{e.name_number}"   # 付ける番号と違う（レビュー M7）
                mismatch += 1
            it.setData(ROLE_WARN, warn)
        msgs = [self._plan_error] if self._plan_error else []
        if mismatch:
            msgs.append(f"ファイル名の号証と、付ける番号が違う証拠が{mismatch}件あります（赤い文字）。"
                        "追加で出す書証なら、開始番号を確かめてください。")
        self.summary_error.setText("\n".join(msgs))
        self.summary_error.setVisible(bool(msgs))
        suggest = self._suggested_start()
        self.start_fix_button.setVisible(bool(mismatch and suggest and not self.evidence.locked))
        if suggest:
            self.start_fix_button.setText(f"開始番号を{suggest}にする")
        n = self.list.count()
        self.count_label.setText(f"{n}件" if n else "")
        self.list.viewport().update()
        self._update_preview()
        self.refresh()

    def _suggested_start(self) -> int:
        """全件のファイル名が号証なら、その最小の番号（追加提出の開始番号の提案）。"""
        es_ = self.evidence.entries
        if not es_ or not all(e.name_number for e in es_):
            return 0
        nums = []
        for e in es_:
            m = stamp.parse_mints_number(e.name_number)
            if m is None:
                return 0
            nums.append(m[1])
        low = min(nums)
        return low if low != self.start_number.value() and low <= stamp.MAX_MAIN_NUMBER else 0

    def _apply_start_from_names(self) -> None:
        n = self._suggested_start()
        if n:
            self.start_number.setValue(n)

    def _on_print_toggled(self, on: bool) -> None:
        self.font_size.setEnabled(on)
        self.color_combo.setEnabled(on)
        self._update_preview()

    def _on_selection(self) -> None:
        self._update_preview()
        if not self._syncing:
            self._apply_lock()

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
        if not hasattr(self, "evidence"):
            return False
        if self.evidence.locked:
            return True   # 「番号付与を解除」
        return self.list.count() > 0 and not self._plan_error

    def refresh(self) -> None:
        super().refresh()
        if hasattr(self, "settings_box"):
            self._update_controls()

    def has_unsaved(self) -> bool:
        return self.evidence.has_unsaved()

    def unsaved_message(self) -> str:
        return "書き出していない分割・墨消しの作業があります（" + "、".join(
            e.name() for e in self.evidence.drafts()[:3]) + "）。"

    def run(self) -> None:
        if self.evidence.locked:
            self.unlock()
            return
        if not self._check_before_stamp():
            return
        try:
            plan = self.current_plan()
        except ValueError as exc:
            self.show_error(str(exc))
            return
        try:
            if self.evidence.stamp is not None:
                self.evidence.retire_outputs_after_stamp()   # 前の番号付きの一式は旧版へ（レビュー H3）
            work = self.evidence.ensure_work_dir()
            out_dir = safepath.make_unique_dir(work, safepath.STEP_STAMP)
        except (OSError, ValueError) as exc:
            self.show_error(f"作業フォルダを作れませんでした：{exc}")
            return
        self._run_ids = self.list.ids()
        self._run_plan = plan
        self._run_revision = self.evidence.revision
        base = str(Path(plan[0]["src_path"]).parent)
        job = Job(stamp.execute_stamps, plan, base,
                  font_size=self.font_size.value(),
                  font_color=COLORS[self.color_combo.currentText()],
                  do_print=self.print_check.isChecked(),
                  with_progress=True, out_dir=str(out_dir))
        self.start_job(job, self._done)

    def _check_before_stamp(self) -> bool:
        """番号を付ける前の確かめ。描きかけ（N5）・外での差し替え（N1）・分割し忘れ（N6）。"""
        drafts = self.evidence.drafts()
        if drafts:
            box = QMessageBox(self)
            box.setWindowTitle(self.TITLE)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setText("次の証拠に、書き出していない作業があります。このまま番号を付けると、"
                        "描いた墨消しの範囲や区切りはどの出力にも入りません。\n\n"
                        + "\n".join(f"・{e.name()}：{e.draft.describe()}" for e in drafts[:MAX_ERRORS_SHOWN]))
            box.addButton("戻って書き出す", QMessageBox.ButtonRole.RejectRole)
            discard = box.addButton("作業を捨てて番号を付ける", QMessageBox.ButtonRole.DestructiveRole)
            box.exec()
            if box.clickedButton() is not discard:
                return False
            self.evidence.discard_drafts()
        changed = self.evidence.changed_outside()
        if changed:
            self.show_error("一覧に入れた後で、次のPDFが外で変わりました。一覧から外して入れ直してください。\n"
                            + "\n".join(f"・{e.name()}：{why}" for e, why in changed[:MAX_ERRORS_SHOWN]))
            return False
        many = self.evidence.many_pages()
        if many:
            ans = QMessageBox.question(
                self, self.TITLE,
                f"{es.MANY_PAGES}ページ以上の証拠があります。分割しないまま、1つの番号を付けますか？\n"
                + "\n".join(f"・{e.name()}（{e.pages}ページ）" for e in many[:MAX_ERRORS_SHOWN]))
            if ans != QMessageBox.StandardButton.Yes:
                return False
        return True

    def _done(self, res: dict) -> None:
        ok, failed = len(res["files"]), res["failed"]
        verb = "番号を付けました" if self.print_check.isChecked() else "ファイル名を番号にそろえました（印字なし）"
        if failed or self.evidence.revision != self._run_revision:
            # 一部でも書き出せなかったら、欠けた一式で先へ進ませない（レビュー M3）
            lines = [f"・{f['src']}：{f['error']}" for f in failed[:MAX_ERRORS_SHOWN]]
            if len(failed) > MAX_ERRORS_SHOWN:
                lines.append(f"…ほか{len(failed) - MAX_ERRORS_SHOWN}件")
            self.show_result(f"{ok}件に{verb}が、一式はそろっていません。出力先：{res['output_dir']}")
            self.show_error(f"{len(failed)}件は書き出せませんでした。直してから、もう一度「番号を付ける」を押してください：\n"
                            + "\n".join(lines))
            return
        before = dict(self.evidence.stamp.numbers) if self.evidence.stamp else {}
        out = Path(res["output_dir"])
        files = {i: str(out / p["out_name"]) for i, p in zip(self._run_ids, self._run_plan)}
        numbers = {i: Path(p["out_name"]).stem for i, p in zip(self._run_ids, self._run_plan)}
        self.evidence.record_stamp(res["output_dir"], files, numbers)
        msg = f"{ok}件に{verb}。出力先：{res['output_dir']}"
        changes = [(before[i], numbers[i]) for i in self._run_ids if i in before and before[i] != numbers[i]]
        self._number_changes = describe_changes(changes) + "（前回の番号付けから）" if changes else ""
        self._update_banner()
        self.show_result(msg, res["output_dir"])
        self.lock_changed.emit()

    def unlock(self) -> None:
        """番号付与を解除する。失うものはないので確かめない（番号付きの出力は古い扱いにするだけ）。"""
        self.evidence.unlock()
        self.clear_messages()
        self.status_message.emit("番号付与を解除しました。番号を付け直すまで、証拠説明書と提出用は書き出せません。")
        self.lock_changed.emit()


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
