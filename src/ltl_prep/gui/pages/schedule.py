"""証拠説明書の画面。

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

番号付与から来た行は、証拠一覧の id で結ぶ。番号を付け直して新しい番号付きの出力が届いても、
同じ id の行の入力はそのまま新しいPDFに付け替え、号証が変わった行は黄色で示す（レビュー M6）。
番号付与を解除している間は、古い番号のPDFで書き出さない（レビュー N3）。
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

from PyQt6.QtCore import QEvent, QRect, Qt
from PyQt6.QtGui import QBrush, QColor, QImage, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
    QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QStyledItemDelegate,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from ...ai import batch, providers
from ...core import safepath, schedule, schedule_local, split
from ...core.dates import to_wareki
from .. import theme
from ..settings_store import PREVIEW_SHARE_DEFAULT, READ_AI, TABLE_FONT_MAX, TABLE_FONT_MIN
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
ROLE_ID = Qt.ItemDataRole.UserRole + 4      # 証拠一覧の id（番号付与から来た行）。まとめた行は先頭の枝番の id
ROLE_MERGED = Qt.ItemDataRole.UserRole + 5  # まとめた直後の中身（分けるときに、その後で直した欄だけを写す）
EDIT_KEYS = ("title", "form", "date", "author", "purpose", "remark")
MERGE_TIP = ("同じ番号の枝番の行（甲003-1・甲003-2・甲003-3）を選んで押すと、"
             "証拠説明書では1行（甲003-1~3）で書きます。ファイル名変換では、この行の枝番のPDFを1つに結合します（手引29頁）。")
SPLIT_TIP = "まとめた行を、まとめる前の行に戻します（まとめた後に入れた中身は、戻した各行に写します）。"
DIFFER_TIP = "まとめた枝番で中身が違っていた欄です（先頭の枝番の中身、日付は最初～最後にしました）。確かめてください。"
GUESS_TIP = "PCの中で推定した下書きです。PDFと見比べて確かめてください（直すと色は消えます）。"
AI_GUESS_TIP = "AIが読み取った下書きです。PDFと見比べて確かめてください（直すと色は消えます）。"
COPIED_TIP = "まとめた行で入れた中身を写しました。この枝番に合っているか確かめてください。"
STALE_NOTE = "番号付与を解除しています。番号を付け直すまで、証拠説明書は書き出せません（古い番号のPDFで作らないため）。"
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
    TITLE = "証拠説明書"
    LEAD = ("番号付きのPDFから証拠説明書（Excel）の下書きを作ります。"
            "表に直接入力できます。「PDF読取」で1ページ目を読み取って埋めることもできます。")
    RUN_LABEL = "Excelに書き出す"
    NEXT_LABEL = "ファイル名変換へ進む"
    BODY_EXPANDS = True

    def build_body(self) -> None:
        self.settings = self.context.get("settings")
        self.keys = self.context.get("keys")
        self._dirty = False
        self._written_once = False
        self._loading = False
        self._loaded_folder = ""
        self._cancel = threading.Event()
        self._filling = False
        self.evidence = self.context.get("evidence")
        self._from_stamp = None   # 番号付与から読み込んだとき、その番号付けの記録（StampRecord）

        self.folder = PathPicker("folder")
        self.folder.changed.connect(self._on_folder_changed)
        self.body.addWidget(self.folder)
        self.stale_note = NoteBox(STALE_NOTE)
        self.stale_note.hide()
        self.body.addWidget(self.stale_note)

        ai_row = QHBoxLayout()
        self.read_button = QPushButton("PDF読取")
        self.read_button.setToolTip("選んだ行の1ページ目を読み取り、空の欄と黄色のままの欄に入れます（手で入れた欄は変えません）。"
                                    "選んでいなければ、標目が空の行をすべて読み取ります。")
        self.read_button.clicked.connect(self._read)
        ai_row.addWidget(self.read_button)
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
        self.zoom_out_button = QPushButton("文字 −")
        self.zoom_out_button.setToolTip("表の文字を小さくします（Ctrl＋マウスのホイールでも変えられます）。")
        self.zoom_out_button.clicked.connect(lambda: self.zoom_table(-1))
        ai_row.addWidget(self.zoom_out_button)
        self.zoom_in_button = QPushButton("文字 ＋")
        self.zoom_in_button.setToolTip("表の文字を大きくします（Ctrl＋マウスのホイールでも変えられます）。")
        self.zoom_in_button.clicked.connect(lambda: self.zoom_table(1))
        ai_row.addWidget(self.zoom_in_button)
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
        self._col_widths = (80, 170, 80, 95, 130, 240, 110, 110)
        for i, w in enumerate(self._col_widths):
            self.table.setColumnWidth(i, w)
        self.table.setItemDelegateForColumn(COL["form"], FormDelegate(self.table))
        self._wide = WideTextDelegate(self.table)
        for k in ("title", "date", "author", "purpose", "remark"):
            self.table.setItemDelegateForColumn(COL[k], self._wide)
        self.table.viewport().installEventFilter(self)   # Ctrl＋ホイールで文字の大きさ
        base_pt = self.table.font().pointSize()
        self._base_pt = base_pt if base_pt > 0 else theme.FONT_POINT_SIZE
        saved = self.settings.table_font_pt if self.settings is not None else 0
        if saved:
            self.set_table_font(saved)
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

    # --- 表の文字の大きさ ---
    def table_font_pt(self) -> int:
        return self.table.font().pointSize() or self._base_pt

    def set_table_font(self, pt: int) -> None:
        pt = max(TABLE_FONT_MIN, min(int(pt), TABLE_FONT_MAX))
        f = self.table.font()
        f.setPointSize(pt)
        self.table.setFont(f)
        ratio = pt / self._base_pt   # 列の幅も文字に合わせて広げる（立証趣旨は残りの幅いっぱい）
        for i, w in enumerate(self._col_widths):
            if i != COL["purpose"]:
                self.table.setColumnWidth(i, round(w * ratio))
        self.table.resizeRowsToContents()
        if hasattr(self, "zoom_in_button"):
            self.zoom_in_button.setEnabled(pt < TABLE_FONT_MAX)
            self.zoom_out_button.setEnabled(pt > TABLE_FONT_MIN)

    def zoom_table(self, step: int) -> None:
        self.set_table_font(self.table_font_pt() + step)
        if self.settings is not None:
            self.settings.table_font_pt = self.table_font_pt()

    def eventFilter(self, obj, ev):  # noqa: N802
        if (obj is self.table.viewport() and ev.type() == QEvent.Type.Wheel
                and ev.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.zoom_table(1 if ev.angleDelta().y() > 0 else -1)
            return True
        return super().eventFilter(obj, ev)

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
        self.follow_stamp()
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
        if folder and self._loaded_folder and Path(folder) == Path(self._loaded_folder) and self._dirty:
            self.add_new_rows()   # 同じフォルダの選び直し：入力は消さず、増えたPDFの行だけ足す（レビュー H4）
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
        if self.evidence is not None and self.evidence.is_stamp_dir(folder):
            self._from_stamp = None
            self.sync_from_stamp()   # 番号付与の出力なら、証拠一覧の id で結ぶ（解除中なら書き出させない）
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
        self._written_once = False
        self._from_stamp = None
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

    def busy_keep(self) -> list:
        """読み取り中も、中止・表の選択・プレビューは使える（表の編集は edit triggers で止める）。"""
        from PyQt6.QtWidgets import QWidget
        return [self.cancel_button, self.preview_button, self.table, self.preview,
                *self.preview.findChildren(QWidget)]

    def _is_busy(self) -> bool:
        return self.runner is not None and self.runner.busy

    def _rows_by_path(self) -> dict[str, int]:
        """今の表の、PDFのパス→行番号。結果は開始時の行番号ではなくパスで戻す。"""
        return {self.row_path(r): r for r in range(self.table.rowCount())}

    def accept_input(self, folder: str, schedule_file: str = "") -> None:
        if self._is_busy():
            self.show_error("読み取りが終わってから、フォルダを替えてください。")
            return
        if self.evidence is not None and self.evidence.is_current_stamp(folder):
            self.sync_from_stamp()
            return
        if self.folder.path() and Path(folder) == Path(self.folder.path()):
            self._on_folder_changed(self.folder.path())
        else:
            self.folder.set_path(folder)

    # --- 番号付与から来た行（証拠一覧の id で結ぶ） ---
    def follow_stamp(self) -> None:
        """番号付与から読み込んだ表で、その後に番号が付け直されていたら、新しい番号に付け替える。"""
        if self._is_busy() or self.evidence is None or self._from_stamp is None:
            return
        st = self.evidence.stamp
        if self.evidence.locked and st is not None and st is not self._from_stamp:
            self.sync_from_stamp()

    def is_stale(self) -> bool:
        """番号付与から読み込んだ表が、今の番号付けと合っていない（解除中・付け直した後）。"""
        if self.evidence is None or self._from_stamp is None:
            return False
        return not self.evidence.locked or self.evidence.stamp is not self._from_stamp

    @staticmethod
    def _key(path: str) -> str:
        return os.path.normcase(str(Path(path).resolve()))

    def sync_from_stamp(self) -> None:
        """今の番号付きの出力を読み込む。前の番号付けの行があれば、入力を id で引き継ぐ。"""
        st = self.evidence.stamp
        id_of = {self._key(p): i for i, p in st.files.items()}
        old_ids = {self._key(p): i for i, p in self._from_stamp.files.items()} if self._from_stamp else {}
        keep = self.table.rowCount() > 0 and self._from_stamp is not None
        old_rows: dict[int, tuple] = {}          # id → (EvidenceItem, 黄色の欄, まとめた行の中身)
        merged_groups: list[tuple] = []          # (各枝番の id, 行の中身, 黄色の欄, まとめた行の parts, まとめた直後の中身)
        if keep:
            for r in range(self.table.rowCount()):
                item, guess = self._row_item(r), self._row_guess(r)
                cell = self.table.item(r, COL["evidence_number"])
                parts = cell.data(ROLE_PARTS)
                if parts:
                    ids = [old_ids.get(self._key(p.path)) for p, _g in parts]
                    merged_groups.append((ids, item, guess, parts, cell.data(ROLE_MERGED) or {}))
                else:
                    i = cell.data(ROLE_ID)
                    if i is not None:
                        old_rows[i] = (item, guess)
        old_numbers = dict(self._from_stamp.numbers) if self._from_stamp else {}
        try:
            items = schedule.collect_items(st.output_dir)
        except OSError as exc:
            self.show_error(f"フォルダを読めませんでした：{exc}")
            return
        new_by_id = {id_of.get(self._key(it.path)): it for it in items}
        lost: list[str] = []
        changed_number = 0
        self.clear_messages()
        self._loading = True
        try:
            self.table.setRowCount(0)
            self.preview.set_pdf("")
            done_groups: set[int] = set()
            for it in items:
                i = id_of.get(self._key(it.path))
                g = next((n for n, grp in enumerate(merged_groups) if i is not None and i in grp[0]), None)
                if g is not None:
                    if g in done_groups:
                        continue
                    done_groups.add(g)
                    changed_number += self._restore_group(merged_groups[g], new_by_id, old_numbers)
                    continue
                if i is not None and i in old_rows:
                    old, guess = old_rows.pop(i)
                    moved = old_numbers.get(i, it.evidence_number) != Path(it.path).stem
                    new = schedule.EvidenceItem(path=it.path, evidence_number=it.evidence_number,
                                                title=old.title, form=old.form, date=old.date, author=old.author,
                                                purpose=old.purpose, remark=old.remark)
                    self._insert_row(self.table.rowCount(), new, guess, entry_id=i)
                    if moved:
                        self._mark_number_changed(self.table.rowCount() - 1, old_numbers.get(i, ""))
                        changed_number += 1
                else:
                    self._insert_row(self.table.rowCount(), it, entry_id=i)
            for old, _g in old_rows.values():   # 一覧から外された証拠の行
                if any(getattr(old, k) for k in AI_KEYS):
                    lost.append(old.evidence_number or Path(old.path).name)
        finally:
            self._loading = False
        was_dirty = self._dirty
        self._loaded_folder = st.output_dir
        self._loading = True
        try:
            self.folder.set_path(st.output_dir)
        finally:
            self._loading = False
        self._from_stamp = st
        self._dirty = was_dirty if keep else False
        msgs = [f"{len(items)}件の証拠を読み込みました。"]
        if keep:
            msgs = ["新しい番号に付け替えました。入力した内容はそのままです。"]
            if changed_number:
                msgs.append(f"号証が変わった行（{changed_number}件）を黄色にしました。")
        self.status_message.emit(" ".join(msgs))
        if lost:
            self.show_error("一覧から外した証拠の行は、入力ごと表から消しました：" + "、".join(lost[:10]))
        self.refresh()

    def _mark_number_changed(self, r: int, before: str) -> None:
        cell = self.table.item(r, COL["evidence_number"])
        cell.setBackground(QBrush(QColor(theme.NOTE_BG)))
        cell.setToolTip(f"番号が変わりました（{before}→{cell.text()}）。内容が合っているか確かめてください。")

    def _restore_group(self, grp, new_by_id: dict, old_numbers: dict) -> int:
        """まとめた行を新しい番号で戻す。番号が変わった・欠けたら、まとめずに枝番ごとの行に分ける。"""
        ids, item, guess, parts, snap = grp
        new_parts = []
        for (p, g), i in zip(parts, ids):
            n = new_by_id.get(i)
            if n is None:
                continue
            new_parts.append((i, schedule.EvidenceItem(
                path=n.path, evidence_number=n.evidence_number, title=p.title, form=p.form, date=p.date,
                author=p.author, purpose=p.purpose, remark=p.remark), g))
        same = (len(new_parts) == len(parts)
                and all(old_numbers.get(i) == Path(n.path).stem for i, n, _g in new_parts))
        if same:
            merged, _differ = schedule.merge_branches([n for _i, n, _g in new_parts])
            for k in EDIT_KEYS:
                setattr(merged, k, getattr(item, k))
            self._insert_row(self.table.rowCount(), merged, guess, [(n, g) for _i, n, g in new_parts],
                             guess_tip=DIFFER_TIP, entry_id=new_parts[0][0] if new_parts else None,
                             merged_snapshot=snap)
            return 0
        for i, n, g in new_parts:
            n2, extra = self._split_values(item, snap, n)
            self._insert_row(self.table.rowCount(), n2, g | extra, entry_id=i, guess_tip=COPIED_TIP)
            self._mark_number_changed(self.table.rowCount() - 1, old_numbers.get(i, ""))
        return len(new_parts)

    def add_new_rows(self) -> None:
        """同じフォルダに増えたPDFの行だけを足す（入力した行はそのまま）。"""
        have = set()
        for r in range(self.table.rowCount()):
            cell = self.table.item(r, COL["evidence_number"])
            parts = cell.data(ROLE_PARTS)
            have |= {self._key(p.path) for p, _g in parts} if parts else {self._key(self.row_path(r))}
        try:
            items = schedule.collect_items(self._loaded_folder)
        except OSError as exc:
            self.show_error(f"フォルダを読めませんでした：{exc}")
            return
        added = 0
        self._loading = True
        try:
            for it in items:
                if self._key(it.path) not in have:
                    self._insert_row(self.table.rowCount(), it)
                    added += 1
        finally:
            self._loading = False
        self.status_message.emit(f"入力はそのままにして、増えたPDFの行を{added}件足しました。" if added
                                 else "入力はそのままです（増えたPDFはありません）。")
        self.refresh()

    def _append_row(self, it: schedule.EvidenceItem) -> None:
        self._insert_row(self.table.rowCount(), it)

    def _insert_row(self, r: int, it: schedule.EvidenceItem, guess: set[str] = frozenset(),
                    parts: list | None = None, guess_tip: str = GUESS_TIP, entry_id: int | None = None,
                    merged_snapshot: dict | None = None) -> None:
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
                cell.setData(ROLE_ID, entry_id)
                if parts:
                    cell.setData(ROLE_PARTS, list(parts))
                    cell.setData(ROLE_MERGED, merged_snapshot if merged_snapshot is not None
                                 else {k: values[k] for k in EDIT_KEYS})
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
        first_id = self.table.item(rows[0], COL["evidence_number"]).data(ROLE_ID)
        self._loading = True
        try:
            for r in sorted(rows, reverse=True):
                self.table.removeRow(r)
            at = rows[0]
            self._insert_row(at, merged, guess, parts, guess_tip=DIFFER_TIP, entry_id=first_id)
        finally:
            self._loading = False
        self._mark_dirty()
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
        id_of = {self._key(p): i for i, p in self._from_stamp.files.items()} if self._from_stamp else {}
        copied = 0
        self._loading = True
        try:
            for r in sorted(targets, reverse=True):
                cell = self.table.item(r, COL["evidence_number"])
                parts = cell.data(ROLE_PARTS)
                snap = cell.data(ROLE_MERGED) or {}
                merged = self._row_item(r)
                self.table.removeRow(r)
                for i, (it, g) in enumerate(parts):
                    new, extra = self._split_values(merged, snap, it)
                    copied += len(extra)
                    self._insert_row(r + i, new, set(g) | extra, guess_tip=COPIED_TIP,
                                     entry_id=id_of.get(self._key(it.path)))
        finally:
            self._loading = False
        self._mark_dirty()
        msg = "まとめる前の行に戻しました。"
        if copied:
            msg += " まとめた後に入れた中身は各行に写し、黄色にしました。確かめてください。"
        self.status_message.emit(msg)
        return True

    @staticmethod
    def _split_values(merged: schedule.EvidenceItem, snap: dict,
                      part: schedule.EvidenceItem) -> tuple[schedule.EvidenceItem, set[str]]:
        """まとめた行を分けるとき、各枝番の行の中身を決める（レビュー M5）。

        まとめた後で直していない欄は、まとめる前のその枝番の中身に戻す。直した欄はその中身を写して黄色にする。
        作成年月日が「最初～最後」の範囲のままなら、各枝番の日付に戻す。
        """
        new = schedule.EvidenceItem(path=part.path, evidence_number=part.evidence_number, title=part.title,
                                    form=part.form, date=part.date, author=part.author, purpose=part.purpose,
                                    remark=part.remark)
        extra: set[str] = set()
        for k in EDIT_KEYS:
            now = getattr(merged, k) or ""
            if now == (snap.get(k) or "") or now == (getattr(part, k) or ""):
                continue
            if k == "date" and any(c in now for c in ("～", "~", "〜")):
                continue
            setattr(new, k, now)
            extra.add(k)
        return new, extra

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
        self._mark_dirty()
        if item is not None:
            self.table.resizeRowToContents(item.row())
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

    def _fillable(self, r: int, key: str) -> bool:
        """読み取りで入れてよい欄：空の欄か、黄色のまま（読み取った下書きで、まだ人が触っていない）の欄。"""
        it = self.table.item(r, COL[key])
        return not it.text().strip() or bool(it.data(ROLE_GUESS))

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
                date=to_wareki(clean(self.cell(r, "date"))),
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
        busy = (self.runner is not None and self.runner.busy) or self.is_busy()
        ok = self.table.rowCount() > 0 and not busy
        self.read_button.setEnabled(ok)
        # 読み取り中に行を組み替えると、結果を返す先の行が変わるため止める
        self.merge_button.setEnabled(ok)
        self.split_button.setEnabled(ok)

    def refresh(self) -> None:
        super().refresh()
        if hasattr(self, "read_button"):
            self._update_ai_button()
            self.follow_stamp()
            self.refresh_stale()
            self.run_button.setToolTip("書き出しました。表を直すと、もう一度書き出せます。"
                                       if self.already_written() else "")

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
        ok = failed = filled = 0
        reasons = []   # 読み取れなかった詳しい理由（同じものは1回だけ）
        self._filling = True
        try:
            for item in res.items:
                r = by_path.get(item.path)
                if r is None:
                    continue
                if item.fields:
                    ok += 1
                    filled += self._fill_ai_row(r, item)
                else:
                    # 理由は備考の後ろに足す（入力した備考は消さない）
                    cur = self.cell(r, "remark").strip()
                    if item.error and item.error not in cur:
                        self.set_cell(r, "remark", f"{cur}、{item.error}" if cur else item.error)
                    if item.detail and item.detail not in reasons:
                        reasons.append(item.detail)
                    failed += 1
        finally:
            self._filling = False
        msg = f"{ok}件を読み取り、{filled}欄に入れました（黄色。PDFと見比べてください。手で入れた欄は変えていません）。"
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

    def _fill_ai_row(self, r: int, item) -> int:
        """AIの結果を、空の欄と黄色のままの欄に入れて黄色にする。
        手で入れた・直した欄は変えない（レビュー H5。読み直しても直したところは消えない）。入れた欄の数を返す。"""
        n = 0
        for k in AI_KEYS:
            v = (item.fields.get(k) or "").strip()
            if not v or not self._fillable(r, k):
                continue
            self.set_cell(r, k, v)
            cell = self.table.item(r, COL[k])
            self._mark_guess(cell)
            cell.setToolTip(AI_GUESS_TIP)
            n += 1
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
        return n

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
                    if k == "remark" or not v or not self._fillable(r, k):
                        continue   # 分からない欄・手で入れた（直した）欄はそのまま
                    self.set_cell(r, k, v)
                    filled += 1
                    cell = self.table.item(r, COL[k])
                    if k not in res.draft.sure:
                        self._mark_guess(cell)
                        unsure += 1
                    elif cell.data(ROLE_GUESS):
                        self._unmark_guess(cell)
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
    def _mark_dirty(self) -> None:
        was = self.already_written()
        self._dirty = True
        if was:
            self.refresh()   # 直したので、もう一度書き出せる

    def already_written(self) -> bool:
        """書き出した後、表を直していないか（ボタンを何度も押して同じものを作らない）。"""
        return getattr(self, "_written_once", False) and not self._dirty

    def can_run(self) -> bool:
        return (hasattr(self, "table") and self.table.rowCount() > 0 and bool(self._loaded_folder)
                and not self.is_stale() and not self.already_written())

    def refresh_stale(self) -> None:
        if hasattr(self, "stale_note"):
            stale = self.is_stale()
            self.stale_note.set_text(STALE_NOTE if self.evidence is not None and not self.evidence.locked else
                                     "番号が付け直されています。この画面を開き直すと、新しい番号に付け替えます。")
            self.stale_note.setVisible(stale)

    def run(self) -> None:
        if self.is_stale():
            self.show_error(STALE_NOTE)
            return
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
        self._written_once = True   # 表を直すまで、同じ中身をもう一度書き出さない
        self.refresh()
        if self.evidence is not None and self._from_stamp is not None:
            self.evidence.register_output(str(Path(dest).parent))   # 番号を付け直したら旧版へ移す
        self.show_result(f"証拠説明書を書き出しました：{dest}", Path(dest).parent,
                         forward_folder=self._loaded_folder, forward_extra=str(dest))
