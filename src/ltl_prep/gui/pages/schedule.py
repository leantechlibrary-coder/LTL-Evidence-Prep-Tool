"""3. 証拠説明書の画面。

番号付きPDFのフォルダを読み、号証ごとの行を表に並べる。表は手で入力・修正できる。
「PDF読取」を押すと、設定の読み取り方で各PDFの1ページ目を読む。
  - OCRで読み取る（既定）：AIを使わず1ページ目の文字（なければローカルOCR）から下書きを作る。
  - AIで読み取る：送るファイルの一覧と1ページ目の画像を確認画面で見せてから送る。
空の欄だけを埋め、確かでない欄は薄い黄色にする（手で直すと色は消える）。
読み取れなかった行は備考に理由を書き、手入力に回す。
最後に「Excelに書き出す」で、新しいフォルダに証拠説明書.xlsx を作る。
表の右には、選んだ行のPDFのプレビューを出す（手入力しながら見るため。隠すこともできる）。
枝番の行（甲003-1〜3）は「枝番をまとめる」で1行（甲003-1~3）にでき、「分ける」で元に戻せる。
まとめた行は、読み取り・プレビューとも先頭の枝番のPDFを使う。
"""
from __future__ import annotations

import threading
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QBrush, QColor, QImage, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QStyledItemDelegate, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from ...ai import batch, providers
from ...core import safepath, schedule, schedule_local, split
from .. import theme
from ..settings_store import PREVIEW_SHARE_DEFAULT, READ_AI
from ..preview import PdfPreview
from ..widgets import GripSplitter, NoteBox, PathPicker, sub_label
from ..worker import Job
from .base import Page

OUTPUT_SUFFIX = "_証拠説明書"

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
AI_KEYS = ("title", "date", "author", "purpose")
ROLE_PATH = Qt.ItemDataRole.UserRole + 1
FAIL_PREFIX = "読み取り失敗"
ROLE_GUESS = Qt.ItemDataRole.UserRole + 2   # PCの中で推定した、確かでない欄
ROLE_PARTS = Qt.ItemDataRole.UserRole + 3   # まとめた行：まとめる前の行 [(EvidenceItem, 黄色の欄)]
MERGE_TIP = ("同じ番号の枝番の行（甲003-1・甲003-2・甲003-3）を選んで押すと、"
             "証拠説明書では1行（甲003-1~3）で書きます。ファイル名変換では、この行の枝番のPDFを1つに結合します（手引29頁）。")
SPLIT_TIP = "まとめた行を、まとめる前の行に戻します（まとめた後に入れた中身は戻した行には入りません）。"
DIFFER_TIP = "まとめた枝番で中身が違っていた欄です（先頭の枝番の中身、日付は最初～最後にしました）。確かめてください。"
GUESS_TIP = "PCの中で推定した下書きです。PDFと見比べて確かめてください（直すと色は消えます）。"
# OCR（AIなし）の読み取りの限界。言い訳ではなく「PCの外に出さない」こととの引き換えとして書く
LOCAL_READ_NOTE = ("書類をPCの外に出さない代わりに、読み取りはAIより控えめです。"
                   "手書き・縦書き・かすれた文字は読めないことがあり、作成者（特に個人名）は空欄になりやすいので、"
                   "PDFと見比べて仕上げてください。")
LOCAL_READ_TIP = ("PCの中だけで読むため、あくまで下書きです。精度が必要なときは、"
                  "設定で「AIで読み取る」に切り替えられます。")
LOCAL_DONE_NOTE = "OCRの下書きです。PDFと見比べて仕上げてください。"


FORM_TIP = ("空のまま（既定）なら、電磁的記録として出す扱いになります（新法の書式）。"
            "紙の原本を出す・写ししかないときだけ「原本」「写し」を選ぶと、標目の後ろに半角スペースを空けて書きます"
            "（備考の「紙を電子化」は書きません）。")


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


class SendConfirmDialog(QDialog):
    """AIに送る前の確認。送り先・モデル・送るファイルの一覧と、選んだファイルの1ページ目を見せる。"""

    def __init__(self, parent, provider: str, model: str, rows: list[tuple[str, str]],
                 with_ocr_text: bool = False):
        super().__init__(parent)
        self.setWindowTitle("AIに送る内容の確認")
        self.resize(760, 520)
        lay = QVBoxLayout(self)
        name = providers.DISPLAY_NAMES[provider]
        if providers.is_local(provider):
            app = "Ollama" if provider == providers.OLLAMA else "LM Studio"
            head = f"このPCの {app}（{model}）で、次の{len(rows)}件の1ページ目を読み取ります。PCの外には送りません。"
        else:
            head = f"{name}（{model}）に、次の{len(rows)}件の1ページ目の画像を送ります。2ページ目以降は送りません。"
        if with_ocr_text:
            head += ("\nこのPCで読み取った1ページ目の文字（最大2,000文字）も添えます"
                     + ("。" if providers.is_local(provider) else "（設定で選んだため）。"))
        lay.addWidget(NoteBox(head))

        mid = QHBoxLayout()
        self.list = QListWidget()
        for label, path in rows:
            it = QListWidgetItem(f"{label or '（号証なし）'}　{Path(path).name}　— 1ページ目")
            it.setData(ROLE_PATH, path)
            self.list.addItem(it)
        self.list.currentItemChanged.connect(self._show)
        mid.addWidget(self.list, 1)
        self.preview = QLabel()
        self.preview.setObjectName("preview")
        self.preview.setFixedSize(260, 360)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mid.addWidget(self.preview)
        lay.addLayout(mid, 1)
        lay.addWidget(sub_label("一覧で選んだファイルの、送る画像（1ページ目）を右に表示しています。"))

        btns = QDialogButtonBox()
        self.send_button = btns.addButton("読み取る" if providers.is_local(provider) else "送信する",
                                          QDialogButtonBox.ButtonRole.AcceptRole)
        self.send_button.setObjectName("primary")
        btns.addButton("やめる", QDialogButtonBox.ButtonRole.RejectRole)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)
        if self.list.count():
            self.list.setCurrentRow(0)

    def _show(self, it, _prev=None) -> None:
        if it is None:
            return
        path = it.data(ROLE_PATH)
        gen = split.iter_thumbnails(path, 250)
        try:
            _i, w, h, stride, data = next(gen)
        except Exception:  # noqa: BLE001
            self.preview.setText("このPDFは表示できません\n（送らずに失敗として扱います）")
            return
        finally:
            gen.close()
        pm = QPixmap.fromImage(QImage(data, w, h, stride, QImage.Format.Format_RGB888).copy())
        self.preview.setPixmap(pm.scaled(250, 350, Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation))


class SchedulePage(Page):
    TITLE = "3. 証拠説明書"
    LEAD = ("番号付きのPDFから証拠説明書（Excel）の下書きを作ります。"
            "表に直接入力できます。「PDF読取」で1ページ目を読み取って埋めることもできます。")
    RUN_LABEL = "Excelに書き出す"
    NEXT_LABEL = "ファイル名変換へ進む"
    BODY_EXPANDS = True

    def build_body(self) -> None:
        self.settings = self.context.get("settings")
        self.keys = self.context.get("keys")
        self._dirty = False
        self._loading = False
        self._loaded_folder = ""
        self._cancel = threading.Event()
        self._filling = False

        self.folder = PathPicker("folder")
        self.folder.changed.connect(self._on_folder_changed)
        self.body.addWidget(self.folder)

        ai_row = QHBoxLayout()
        self.dest_label = sub_label()
        ai_row.addWidget(self.dest_label, 1)
        self.merge_button = QPushButton("枝番をまとめる")
        self.merge_button.setToolTip(MERGE_TIP)
        self.merge_button.clicked.connect(self._merge_selected)
        ai_row.addWidget(self.merge_button)
        self.split_button = QPushButton("分ける")
        self.split_button.setToolTip(SPLIT_TIP)
        self.split_button.clicked.connect(self._split_selected)
        ai_row.addWidget(self.split_button)
        self.read_button = QPushButton("PDF読取")
        self.read_button.setToolTip("選んだ行の1ページ目を読み取ります。選んでいなければ、標目が空の行をすべて読み取ります。")
        self.read_button.clicked.connect(self._read)
        ai_row.addWidget(self.read_button)
        self.preview_button = QPushButton("プレビューを隠す")
        self.preview_button.setToolTip("表の右に、選んだ行のPDFを表示します。")
        self.preview_button.clicked.connect(self._toggle_preview)
        ai_row.addWidget(self.preview_button)
        self.cancel_button = QPushButton("中止")
        self.cancel_button.clicked.connect(self._cancel.set)
        self.cancel_button.hide()
        ai_row.addWidget(self.cancel_button)
        self.body.addLayout(ai_row)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels([h for _k, h, _e in COLUMNS])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setWordWrap(True)
        hh = self.table.horizontalHeader()
        for i, w in enumerate((80, 170, 80, 95, 130, 240, 110, 110)):
            self.table.setColumnWidth(i, w)
        self.table.setItemDelegateForColumn(COL["form"], FormDelegate(self.table))
        self.table.horizontalHeaderItem(COL["form"]).setToolTip(FORM_TIP)
        hh.setSectionResizeMode(COL["purpose"], QHeaderView.ResizeMode.Stretch)
        hh.setMinimumSectionSize(60)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.currentCellChanged.connect(self._on_current_changed)

        # 表の右に、選んだ行のPDFを出す（手入力しながら証拠を見るため）
        self.preview = PdfPreview()
        # 境界は動かせる（つまみの点・カーソル・ホバーの色で示す）。幅の割合は次回も使う
        self.splitter = GripSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.table)
        self.splitter.addWidget(self.preview)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self._splitter_placed = False
        self.splitter.splitterMoved.connect(self._remember_preview_share)
        self.body.addWidget(self.splitter, 1)

        self.body.addWidget(sub_label(
            "作成年月日は「2024年3月15日」のように入れると、書き出すときに「R6.3.15」の形にします。"
            "裁判所名・事件番号などの見出しは、書き出したExcelで入力してください。"))
        self.refresh_destination()

    # --- 送り先の表示 ---
    def refresh_destination(self) -> None:
        if self.settings is None:
            self.dest_label.setText("")
            return
        if self.settings.read_mode != READ_AI:
            self.dest_label.setText("読み取り方：OCR（このPCの中だけ。通信しません）")
            self.dest_label.setToolTip(LOCAL_READ_TIP)
            self._update_ai_button()
            return
        p = self.settings.provider
        model = self.settings.model(p) or "（未選択）"
        self.dest_label.setToolTip("")
        self.dest_label.setText(f"読み取り方：AI（{providers.DISPLAY_NAMES[p]}　モデル：{model}）")
        self._update_ai_button()

    def showEvent(self, e):  # noqa: N802 — 設定画面から戻ったときに表示を合わせる
        self.refresh_destination()
        super().showEvent(e)
        if not self._splitter_placed:
            self._splitter_placed = True
            self.place_splitter()

    def place_splitter(self) -> None:
        """プレビューの幅を、覚えている割合（既定は広め）にする。PDFは欄の幅に合わせて描くので、広いほど大きく見える。"""
        share = self.settings.preview_share if self.settings is not None else PREVIEW_SHARE_DEFAULT
        total = max(sum(self.splitter.sizes()), self.splitter.width(), 1)
        right = round(total * share / 100)
        self.splitter.setSizes([total - right, right])

    def _remember_preview_share(self, *_):
        sizes = self.splitter.sizes()
        if self.settings is not None and sum(sizes) > 0 and self.preview.isVisible():
            self.settings.preview_share = round(sizes[1] * 100 / sum(sizes))

    # --- 読み込み ---
    def _on_folder_changed(self, folder: str) -> None:
        if self._loading:
            return
        if self._is_busy():
            self.show_error("読み取りが終わってから、フォルダを替えてください。")
            self._loading = True
            try:
                self.folder.set_path(self._loaded_folder) if self._loaded_folder else self.folder.clear()
            finally:
                self._loading = False
            return
        if self._dirty and folder != self._loaded_folder:
            ans = QMessageBox.question(
                self, "証拠説明書",
                "入力した内容をまだ書き出していません。別のフォルダを読み込むと、入力は消えます。読み込みますか？")
            if ans != QMessageBox.StandardButton.Yes:
                self._loading = True
                try:
                    if self._loaded_folder:
                        self.folder.set_path(self._loaded_folder)
                    else:
                        self.folder.clear()
                finally:
                    self._loading = False
                return
        self.load_folder(folder)

    def load_folder(self, folder: str) -> None:
        self.clear_messages()
        self._loading = True
        try:
            self.table.setRowCount(0)
            self.preview.set_pdf("")
            items = schedule.collect_items(folder) if folder else []
            for it in items:
                self._append_row(it)
        except OSError as exc:
            self.show_error(f"フォルダを読めませんでした：{exc}")
            items = []
        finally:
            self._loading = False
        self._loaded_folder = folder
        self._dirty = False
        if folder and not items:
            self.show_error("このフォルダにはPDFがありません。")
        elif items:
            self.status_message.emit(f"{len(items)}件の証拠を読み込みました。")
        self._update_ai_button()
        self.refresh()

    def set_busy(self, busy: bool) -> None:
        super().set_busy(busy)
        # 読み取り中にフォルダを替えると、結果を返す先の行がなくなる（レビュー H4）
        self.folder.setEnabled(not busy)

    def _is_busy(self) -> bool:
        return self.runner is not None and self.runner.busy

    def _rows_by_path(self) -> dict[str, int]:
        """今の表の、PDFのパス→行番号。結果は開始時の行番号ではなくパスで戻す。"""
        return {self.row_path(r): r for r in range(self.table.rowCount())}

    def accept_input(self, folder: str, schedule_file: str = "") -> None:
        if self._is_busy():
            self.show_error("読み取りが終わってから、フォルダを替えてください。")
            return
        if self.folder.path() and Path(folder) == Path(self.folder.path()):
            self._on_folder_changed(self.folder.path())
        else:
            self.folder.set_path(folder)

    def _append_row(self, it: schedule.EvidenceItem) -> None:
        self._insert_row(self.table.rowCount(), it)

    def _insert_row(self, r: int, it: schedule.EvidenceItem, guess: set[str] = frozenset(),
                    parts: list | None = None, guess_tip: str = GUESS_TIP) -> None:
        """r 行目に行を入れる。parts はまとめた行のときだけ（まとめる前の行と、その黄色の欄）。"""
        self.table.insertRow(r)
        paths = [p.path for p, _g in parts] if parts else [it.path]
        file_text = Path(paths[0]).name + (f" ほか{len(paths) - 1}件" if len(paths) > 1 else "")
        values = {"evidence_number": it.evidence_number, "title": it.title, "form": it.form, "date": it.date,
                  "author": it.author, "purpose": it.purpose, "remark": it.remark,
                  "file": file_text}
        for key, _h, editable in COLUMNS:
            cell = QTableWidgetItem(values[key])
            if not editable:
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if key == "evidence_number":
                cell.setData(ROLE_PATH, paths[0])
                cell.setToolTip("\n".join(paths))
                if parts:
                    cell.setData(ROLE_PARTS, list(parts))
            if key == "file" and len(paths) > 1:
                cell.setToolTip("\n".join(Path(p).name for p in paths))
            self.table.setItem(r, COL[key], cell)
            if key in guess:
                self._mark_guess(cell)
                cell.setToolTip(guess_tip)
        self.table.setRowHeight(r, 56)

    # --- 枝番をまとめる・分ける ---
    def _selected_rows(self) -> list[int]:
        return sorted({i.row() for i in self.table.selectionModel().selectedRows()})

    def _row_item(self, r: int) -> schedule.EvidenceItem:
        """表の r 行目を、書き出す前の形（整える前）で取り出す。"""
        parts = self.table.item(r, COL["evidence_number"]).data(ROLE_PARTS) or []
        return schedule.EvidenceItem(
            path=self.row_path(r), evidence_number=self.cell(r, "evidence_number"),
            title=self.cell(r, "title"), form=self.cell(r, "form"), date=self.cell(r, "date"),
            author=self.cell(r, "author"), purpose=self.cell(r, "purpose"), remark=self.cell(r, "remark"),
            parts=[p for p, _g in parts])

    def _row_guess(self, r: int) -> set[str]:
        return {k for k in (*AI_KEYS, "form", "remark")
                if self.table.item(r, COL[k]) is not None and self.table.item(r, COL[k]).data(ROLE_GUESS)}

    def merge_rows(self, rows: list[int]) -> bool:
        """選んだ枝番の行を1行にまとめる（テストからも呼ぶ）。"""
        self.clear_messages()
        items = [self._row_item(r) for r in rows]
        err = schedule.merge_error(items)
        if err:
            self.show_error(err)
            return False
        merged, differ = schedule.merge_branches(items)
        by_path = {it.path: (it, self._row_guess(r)) for r, it in zip(rows, items)}
        parts = [by_path[p.path] for p in merged.parts]
        guess = set(differ)
        for _it, g in parts:   # 確かめていない欄は、まとめても黄色のまま
            guess |= {k for k in g if getattr(merged, k)}
        self._loading = True
        try:
            for r in sorted(rows, reverse=True):
                self.table.removeRow(r)
            at = rows[0]
            self._insert_row(at, merged, guess, parts, guess_tip=DIFFER_TIP)
        finally:
            self._loading = False
        self._dirty = True
        self.table.selectRow(at)
        msg = f"{merged.evidence_number} の1行にまとめました（ファイル名変換では、PDFを1つに結合します）。"
        if differ:
            msg += " 枝番ごとに中身が違った欄を黄色にしたので、確かめてください。"
        self.status_message.emit(msg)
        return True

    def split_rows(self, rows: list[int]) -> bool:
        """まとめた行を、まとめる前の行に戻す（テストからも呼ぶ）。"""
        self.clear_messages()
        targets = [r for r in rows if self.table.item(r, COL["evidence_number"]).data(ROLE_PARTS)]
        if not targets:
            self.show_error("まとめた行（甲003-1~3 のような行）を選んでください。")
            return False
        self._loading = True
        try:
            for r in sorted(targets, reverse=True):
                parts = self.table.item(r, COL["evidence_number"]).data(ROLE_PARTS)
                self.table.removeRow(r)
                for i, (it, g) in enumerate(parts):
                    self._insert_row(r + i, it, g)
        finally:
            self._loading = False
        self._dirty = True
        self.status_message.emit("まとめる前の行に戻しました。")
        return True

    def _merge_selected(self) -> None:
        self.merge_rows(self._selected_rows())

    def _split_selected(self) -> None:
        self.split_rows(self._selected_rows())

    def _on_current_changed(self, row: int, _col: int, _prev_row: int, _prev_col: int) -> None:
        it = self.table.item(row, COL["evidence_number"]) if 0 <= row < self.table.rowCount() else None
        self.preview.set_pdf(it.data(ROLE_PATH) if it is not None else "")

    def _toggle_preview(self) -> None:
        show = self.preview.isHidden()
        self.preview.setVisible(show)
        self.preview_button.setText("プレビューを隠す" if show else "プレビューを表示")

    def _on_item_changed(self, item) -> None:
        if self._loading:
            return
        self._dirty = True
        if not self._filling and item is not None and item.data(ROLE_GUESS):
            self._unmark_guess(item)   # 人が直した（確かめた）欄は色を消す
        if item is not None and item.column() == COL["form"]:
            self._drop_paper_remark(item.row())

    def _drop_paper_remark(self, r: int) -> None:
        """原本・写しを選んだ行は、備考の「紙を電子化」を消す（電磁的記録として出さないため）。"""
        cur = self.cell(r, "remark")
        new = schedule.remark_for_form(cur, self.cell(r, "form"))
        if new != cur:
            self.set_cell(r, "remark", new)

    def _mark_guess(self, item) -> None:
        item.setData(ROLE_GUESS, True)
        item.setBackground(QBrush(QColor(theme.NOTE_BG)))
        item.setToolTip(GUESS_TIP)

    def _unmark_guess(self, item) -> None:
        item.setData(ROLE_GUESS, None)
        item.setData(Qt.ItemDataRole.BackgroundRole, None)
        item.setToolTip("")

    def guessed_keys(self, r: int) -> set[str]:
        return {k for k in AI_KEYS if self.table.item(r, COL[k]).data(ROLE_GUESS)}

    # --- 表の読み書き ---
    def row_path(self, r: int) -> str:
        return self.table.item(r, COL["evidence_number"]).data(ROLE_PATH)

    def cell(self, r: int, key: str) -> str:
        it = self.table.item(r, COL[key])
        return it.text() if it is not None else ""

    def set_cell(self, r: int, key: str, value: str) -> None:
        self.table.item(r, COL[key]).setText(value)

    def items(self) -> list[schedule.EvidenceItem]:
        out = []
        for r in range(self.table.rowCount()):
            clean = schedule.clean_text
            out.append(schedule.EvidenceItem(
                path=self.row_path(r),
                evidence_number=clean(self.cell(r, "evidence_number")),
                title=clean(self.cell(r, "title")),
                date=schedule.to_wareki(clean(self.cell(r, "date"))),
                author=clean(self.cell(r, "author")),
                purpose=clean(self.cell(r, "purpose")),
                remark=clean(self.cell(r, "remark")),
                form=self.cell(r, "form") if self.cell(r, "form") in schedule.FORMS else "",
            ))
        return out

    def has_unsaved(self) -> bool:
        return self._dirty

    def unsaved_message(self) -> str:
        return "証拠説明書の入力をまだ書き出していません。"

    # --- AIで読み取る ---
    def ai_target_rows(self) -> list[int]:
        """選んだ行。選んでいなければ標目が空の行すべて。"""
        sel = self._selected_rows()
        if sel:
            return sel
        return [r for r in range(self.table.rowCount()) if not self.cell(r, "title").strip()]

    def _update_ai_button(self) -> None:
        busy = self.runner is not None and self.runner.busy
        ok = self.table.rowCount() > 0 and not busy
        self.read_button.setEnabled(ok)
        # 読み取り中に行を組み替えると、結果を返す先の行が変わるため止める
        self.merge_button.setEnabled(ok)
        self.split_button.setEnabled(ok)

    def refresh(self) -> None:
        super().refresh()
        if hasattr(self, "read_button"):
            self._update_ai_button()

    def _read(self) -> None:
        """「PDF読取」。設定の読み取り方（既定はOCR）で読む。"""
        if self.settings is not None and self.settings.read_mode == READ_AI:
            self._ask_ai()
        else:
            self._ask_local()

    def _ask_ai(self) -> None:
        self.clear_messages()
        rows = self.ai_target_rows()
        if not rows:
            self.show_error("読み取る行がありません（標目がすべて埋まっています）。読み取り直す行を選んでから押してください。")
            return
        p = self.settings.provider
        model = self.settings.model(p)
        if not model:
            self.show_error("モデルが選ばれていません。設定画面でモデルを選んでください。")
            return
        key = "" if providers.is_local(p) else self.keys.get(p)
        if not providers.is_local(p) and not key:
            self.show_error(f"{providers.DISPLAY_NAMES[p]} のAPIキーが設定されていません。「設定」画面で設定してください。")
            return
        listing = [(self.cell(r, "evidence_number"), self.row_path(r)) for r in rows]
        with_text = batch.wants_ocr_text(p, self.settings.ocr_text_to_cloud)
        dlg = SendConfirmDialog(self, p, model, listing, with_ocr_text=with_text)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.start_ai(rows, p, model, key)

    def start_ai(self, rows: list[int], provider: str, model: str, key: str) -> bool:
        """確認を経たあとの送信（テストからも呼ぶ）。"""
        self._cancel.clear()
        paths = [self.row_path(r) for r in rows]
        cloud_text = self.settings.ocr_text_to_cloud if self.settings is not None else False
        job = Job(batch.read_fields, paths, provider, model, key,
                  should_stop=self._cancel.is_set, with_progress=True,
                  with_ocr_text=batch.wants_ocr_text(provider, cloud_text))
        self._ai_rows = rows
        started = self.start_job(job, self._ai_done)
        if started:
            self.cancel_button.show()
            for b in (self.read_button, self.merge_button, self.split_button):
                b.setEnabled(False)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        return started

    def _ai_done(self, res: batch.BatchResult) -> None:
        self.cancel_button.hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                   | QAbstractItemView.EditTrigger.EditKeyPressed
                                   | QAbstractItemView.EditTrigger.AnyKeyPressed)
        by_path = self._rows_by_path()
        ok = failed = 0
        reasons = []   # 読み取れなかった詳しい理由（同じものは1回だけ）
        for item in res.items:
            r = by_path.get(item.path)
            if r is None:
                continue
            if item.fields:
                for k in AI_KEYS:
                    self.set_cell(r, k, item.fields.get(k, ""))
                if self.settings is None or self.settings.paper_remark:
                    d = schedule_local.Draft(scanned=item.scanned)
                    if item.scanned:
                        d.remark = schedule_local.PAPER_SCAN_REMARK
                        d.notes["remark"] = "紙をスキャンしたPDFと判断し、「紙を電子化」を入れました。"
                    elif item.scanned is False:
                        d.notes["remark"] = "もともとデータの書類と判断し、「紙を電子化」を入れていません。"
                    self._fill_remark(r, d)
                if self.cell(r, "remark").startswith(FAIL_PREFIX):
                    self.set_cell(r, "remark", "")
                ok += 1
            else:
                self.set_cell(r, "remark", item.error)
                if item.detail and item.detail not in reasons:
                    reasons.append(item.detail)
                failed += 1
        msg = f"{ok}件を読み取りました。"
        if failed:
            msg += f" {failed}件は読み取れなかったので、備考に理由を書きました。手で入力してください。"
        left = len(self._ai_rows) - len(res.items)
        if res.cancelled:
            msg += f" 中止したため、{left}件は読み取っていません。"
        self.status_message.emit(msg)
        errors = []
        if res.stopped:
            errors.append(res.stopped + (f"（{left}件は読み取っていません）" if left else ""))
        if reasons:
            errors.append("読み取れなかった理由：" + " / ".join(reasons[:3]))
        if errors:
            self.show_error("\n".join(errors))
        self._update_ai_button()

    # --- PCの中で読み取る（AIなし） ---
    def _ask_local(self) -> None:
        self.clear_messages()
        rows = self.ai_target_rows()
        if not rows:
            self.show_error("読み取る行がありません（標目がすべて埋まっています）。読み取り直す行を選んでから押してください。")
            return
        self.start_local(rows)

    def start_local(self, rows: list[int]) -> bool:
        self._cancel.clear()
        paths = [self.row_path(r) for r in rows]
        paper = self.settings.paper_remark if self.settings is not None else True
        job = Job(schedule_local.draft_many, paths, should_stop=self._cancel.is_set, with_progress=True,
                  paper_remark=paper)
        self._ai_rows = rows
        started = self.start_job(job, self._local_done)
        if started:
            self.cancel_button.show()
            for b in (self.read_button, self.merge_button, self.split_button):
                b.setEnabled(False)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        return started

    def _local_done(self, results: list[schedule_local.DraftResult]) -> None:
        self.cancel_button.hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                   | QAbstractItemView.EditTrigger.EditKeyPressed
                                   | QAbstractItemView.EditTrigger.AnyKeyPressed)
        by_path = self._rows_by_path()
        filled = unsure = failed = 0
        self._filling = True
        try:
            for res in results:
                r = by_path.get(res.path)
                if r is None:
                    continue
                if res.draft is None:
                    if not self.cell(r, "remark").strip():
                        self.set_cell(r, "remark", f"{FAIL_PREFIX}（{res.error}）")
                    failed += 1
                    continue
                self._fill_remark(r, res.draft)
                for k, v in res.draft.fields().items():
                    if k == "remark" or not v or self.cell(r, k).strip():
                        continue   # 分からない欄・入力済みの欄はそのまま
                    self.set_cell(r, k, v)
                    filled += 1
                    if k not in res.draft.sure:
                        self._mark_guess(self.table.item(r, COL[k]))
                        unsure += 1
        finally:
            self._filling = False
        msg = f"{len(results) - failed}件を読み取り、{filled}欄を埋めました。"
        if unsure:
            msg += f" 黄色の{unsure}欄は確かでないので、PDFと見比べてください。"
        if failed:
            msg += f" {failed}件は読み取れませんでした（備考に理由）。"
        left = len(self._ai_rows) - len(results)
        if left:
            msg += f" 中止したため、{left}件は読み取っていません。"
        msg += " " + LOCAL_DONE_NOTE
        self.status_message.emit(msg)
        self._update_ai_button()

    def _fill_remark(self, r: int, draft) -> None:
        """備考に「紙を電子化」「R6.3頃作成」を足す（号証の重複の注意など、今ある文は消さない）。"""
        item = self.table.item(r, COL["remark"])
        cur = self.cell(r, "remark").strip()
        if cur.startswith(FAIL_PREFIX):
            cur = ""
        parts = [p for p in cur.split("、") if p] if cur else []
        for p in (draft.remark.split("、") if draft.remark else []):
            if p == schedule.PAPER_SCAN_REMARK and self.cell(r, "form") in ("原本", "写し"):
                continue   # 原本・写しで出す行には書かない
            if p and p not in parts:
                parts.append(p)
        new = "、".join(parts)
        if new != self.cell(r, "remark"):
            self.set_cell(r, "remark", new)
        note = draft.notes.get("remark", "")
        if note and draft.scanned is False:
            # もともとデータの書類と判断して入れなかった：人に確かめてもらう
            self._mark_guess(item)
            item.setToolTip(note)
        elif note:
            item.setToolTip(note)

    # --- 書き出し ---
    def can_run(self) -> bool:
        return hasattr(self, "table") and self.table.rowCount() > 0 and bool(self._loaded_folder)

    def run(self) -> None:
        items = self.items()
        folder = self._loaded_folder
        problems = schedule.check_items(items)
        if problems:
            more = f"\nほか{len(problems) - 10}件" if len(problems) > 10 else ""
            self.show_error("書き出せません。次の行を直してください。\n"
                            + "\n".join(problems[:10]) + more)
            return
        n_guess, n_empty = self.count_unchecked()
        if (n_guess or n_empty) and not self.confirm_write(n_guess, n_empty):
            return
        old_style = self.settings.old_style if self.settings is not None else False

        def write():
            data = schedule.build_schedule_xlsx(items, old_style=old_style)   # 中身を作り終えてから出力フォルダを作る
            out_dir = safepath.make_output_dir(folder, OUTPUT_SUFFIX, safepath.STEP_SCHEDULE)
            dest = safepath.safe_output_path(out_dir, schedule.OUTPUT_NAME)
            with safepath.open_new(dest) as f:
                f.write(data)
            return dest
        self.start_job(Job(write), self._written)

    def count_unchecked(self) -> tuple[int, int]:
        """(黄色のままの欄, 空の欄) の数。空は標目・作成年月日・作成者・立証趣旨だけ数える。"""
        guess = empty = 0
        for r in range(self.table.rowCount()):
            for k in (*AI_KEYS, "remark"):
                it = self.table.item(r, COL[k])
                if it is not None and it.data(ROLE_GUESS):
                    guess += 1
            empty += sum(1 for k in AI_KEYS if not self.cell(r, k).strip())
        return guess, empty

    def confirm_write(self, n_guess: int, n_empty: int) -> bool:
        """書き出す前の確認（止めはしない）。"""
        parts = []
        if n_guess:
            parts.append(f"確かめていない黄色の欄が{n_guess}")
        if n_empty:
            parts.append(f"空の欄が{n_empty}")
        ans = QMessageBox.question(self, "証拠説明書", "、".join(parts) + "あります。このまま書き出しますか？")
        return ans == QMessageBox.StandardButton.Yes

    def _written(self, dest) -> None:
        self._dirty = False
        self.show_result(f"証拠説明書を書き出しました：{dest}", Path(dest).parent,
                         forward_folder=self._loaded_folder, forward_extra=str(dest))
