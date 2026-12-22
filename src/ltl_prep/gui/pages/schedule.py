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
from dataclasses import replace
from pathlib import Path

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QMessageBox, QPushButton, QWidget

from ...ai import batch, providers
from ...core import safepath, schedule, schedule_local
from ...core.dates import to_wareki
from ..evidence_table import AI_KEYS, COPIED_TIP, DIFFER_TIP, EDIT_KEYS, EvidenceTable, Row, split_part, with_values
from ..preview import PdfPreview
from ..send_confirm import SendConfirmDialog
from ..settings_store import PREVIEW_SHARE_DEFAULT, READ_AI, TABLE_FONT_MAX, TABLE_FONT_MIN
from ..widgets import GripSplitter, NoteBox, PathPicker, and_more, sub_label
from ..worker import Job
from .base import Page

OUTPUT_SUFFIX = "_証拠説明書"

FAIL_PREFIX = "読み取り失敗"
MERGE_TIP = ("同じ番号の枝番の行（甲003-1・甲003-2・甲003-3）を選んで押すと、"
             "証拠説明書では1行（甲003-1~3）で書きます。ファイル名変換では、この行の枝番のPDFを1つに結合します（手引29頁）。")
SPLIT_TIP = "まとめた行を、まとめる前の行に戻します（まとめた後に入れた中身は、戻した各行に写します）。"
AI_GUESS_TIP = "AIが読み取った下書きです。PDFと見比べて確かめてください（直すと色は消えます）。"
STALE_NOTE = "番号付与を解除しています。番号を付け直すまで、証拠説明書は書き出せません（古い番号のPDFで作らないため）。"
# OCR（AIなし）の読み取りの限界。言い訳ではなく「PCの外に出さない」こととの引き換えとして書く
LOCAL_READ_NOTE = ("書類をPCの外に出さない代わりに、読み取りはAIより控えめです。"
                   "手書き・縦書き・かすれた文字は読めないことがあり、作成者（特に個人名）は空欄になりやすいので、"
                   "PDFと見比べて仕上げてください。")
LOCAL_READ_TIP = ("PCの中だけで読むため、あくまで下書きです。精度が必要なときは、"
                  "設定で「AIで読み取る」に切り替えられます。")
LOCAL_DONE_NOTE = "OCRの下書きです。PDFと見比べて仕上げてください。"

NOTHING_TO_READ = ("読み取る行がありません（標目がすべて埋まっています）。"
                   "読み取り直す行を選んでから押してください。")
BUSY_FOLDER = "読み取りが終わってから、フォルダを替えてください。"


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
        self._loaded_folder = ""
        self._cancel = threading.Event()
        self.evidence = self.context.get("evidence")
        self._from_stamp = None   # 番号付与から読み込んだとき、その番号付けの記録（StampRecord）

        self.folder = PathPicker("folder")
        self.folder.changed.connect(self._on_folder_changed)
        self.body.addWidget(self.folder)
        self.stale_note = NoteBox(STALE_NOTE)
        self.stale_note.hide()
        self.body.addWidget(self.stale_note)

        row = QHBoxLayout()

        def button(text: str, tip: str, clicked) -> QPushButton:
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(clicked)
            row.addWidget(b)
            return b
        self.read_button = button(
            "PDF読取", "選んだ行の1ページ目を読み取り、空の欄と黄色のままの欄に入れます（手で入れた欄は変えません）。"
                       "選んでいなければ、標目が空の行をすべて読み取ります。", self._read)
        self.dest_label = sub_label()
        row.addWidget(self.dest_label, 1)
        self.merge_button = button("枝番をまとめる", MERGE_TIP, lambda: self.merge_rows(self.table.selected_rows()))
        self.split_button = button("分ける", SPLIT_TIP, lambda: self.split_rows(self.table.selected_rows()))
        self.zoom_out_button = button("文字 −", "表の文字を小さくします（Ctrl＋マウスのホイールでも変えられます）。",
                                      lambda: self.zoom_table(-1))
        self.zoom_in_button = button("文字 ＋", "表の文字を大きくします（Ctrl＋マウスのホイールでも変えられます）。",
                                     lambda: self.zoom_table(1))
        self.preview_button = button("プレビューを隠す", "表の右に、選んだ行のPDFを表示します。", self._toggle_preview)
        self.cancel_button = button("中止", "", self._cancel.set)
        self.cancel_button.hide()
        self.body.addLayout(row)

        self.table = EvidenceTable()
        saved = self.settings.table_font_pt if self.settings is not None else 0
        if saved:
            self.set_table_font(saved)
        self.table.zoom_requested.connect(self.zoom_table)
        self.table.edited.connect(self._mark_dirty)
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
        return self.table.font_pt()

    def set_table_font(self, pt: int) -> None:
        self.table.set_font_pt(pt)
        self.zoom_in_button.setEnabled(self.table_font_pt() < TABLE_FONT_MAX)
        self.zoom_out_button.setEnabled(self.table_font_pt() > TABLE_FONT_MIN)

    def zoom_table(self, step: int) -> None:
        self.set_table_font(self.table_font_pt() + step)
        if self.settings is not None:
            self.settings.table_font_pt = self.table_font_pt()

    # --- 送り先の表示 ---
    def refresh_destination(self) -> None:
        text = tip = ""
        if self.settings is not None and self.settings.read_mode == READ_AI:
            p = self.settings.provider
            model = self.settings.model(p) or "（未選択）"
            text = f"読み取り方：AI（{providers.DISPLAY_NAMES[p]}　モデル：{model}）"
        elif self.settings is not None:
            text, tip = "読み取り方：OCR（このPCの中だけ。通信しません）", LOCAL_READ_TIP
        self.dest_label.setText(text)
        self.dest_label.setToolTip(tip)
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
    def _set_folder(self, folder: str) -> None:
        """フォルダの欄の表示だけを変える（読み込みは起こさない）。"""
        with QSignalBlocker(self.folder):
            if folder:
                self.folder.set_path(folder)
            else:
                self.folder.clear()

    def _on_folder_changed(self, folder: str) -> None:
        if self._is_busy():
            self.show_error(BUSY_FOLDER)
            self._set_folder(self._loaded_folder)
            return
        if folder and self._loaded_folder and Path(folder) == Path(self._loaded_folder) and self._dirty:
            self.add_new_rows()   # 同じフォルダの選び直し：入力は消さず、増えたPDFの行だけ足す（レビュー H4）
            return
        if self._dirty and folder != self._loaded_folder:
            ans = QMessageBox.question(
                self, "証拠説明書",
                "入力した内容をまだ書き出していません。別のフォルダを読み込むと、入力は消えます。読み込みますか？")
            if ans != QMessageBox.StandardButton.Yes:
                self._set_folder(self._loaded_folder)
                return
        if self.evidence is not None and self.evidence.is_stamp_dir(folder):
            self._from_stamp = None
            self.sync_from_stamp()   # 番号付与の出力なら、証拠一覧の id で結ぶ（解除中なら書き出させない）
            return
        self.load_folder(folder)

    def _collect(self, folder: str) -> list[schedule.EvidenceItem] | None:
        """フォルダの証拠。読めなければ画面に理由を出して None。"""
        try:
            return schedule.collect_items(folder)
        except OSError as exc:
            self.show_error(f"フォルダを読めませんでした：{exc}")
            return None

    def _clear_table(self) -> None:
        self.table.setRowCount(0)
        self.preview.set_pdf("")

    def load_folder(self, folder: str) -> None:
        self.clear_messages()
        items = (self._collect(folder) if folder else None) or []
        with self.table.loading():
            self._clear_table()
            for it in items:
                self.table.append(Row(it))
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
        return [self.cancel_button, self.preview_button, self.table, self.preview,
                *self.preview.findChildren(QWidget)]

    def _is_busy(self) -> bool:
        return self.runner is not None and self.runner.busy

    def accept_input(self, folder: str, schedule_file: str = "") -> None:
        if self._is_busy():
            self.show_error(BUSY_FOLDER)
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
        st, before = self.evidence.stamp, self._from_stamp
        keep = before is not None and self.table.rowCount() > 0
        old = [self.table.row_data(r) for r in range(self.table.rowCount())] if keep else []
        items = self._collect(st.output_dir)
        if items is None:
            return
        id_of = {self._key(p): i for i, p in st.files.items()}
        new = {id_of.get(self._key(it.path), it.path): it for it in items}   # 一覧にないPDFはパスを鍵にする
        singles = {row.entry_id: row for row in old if not row.parts and row.entry_id is not None}
        group_of = {p.entry_id: row for row in old for p in row.parts if p.entry_id is not None}
        changed: list[tuple[int, str]] = []   # 号証が変わった行（行番号, 前の号証）
        done: list[Row] = []
        self.clear_messages()
        with self.table.loading():
            self._clear_table()
            for i, it in new.items():
                group = group_of.get(i)
                if group is not None:
                    if not any(group is g for g in done):
                        done.append(group)
                        changed += self._restore_group(group, new, before.numbers)
                    continue
                entry_id = i if isinstance(i, int) else None
                kept = singles.pop(i, None)
                if kept is None:
                    self.table.append(Row(it, entry_id=entry_id))
                    continue
                r = self.table.append(replace(kept, item=with_values(it, kept.item)))
                if before.numbers.get(i, it.evidence_number) != Path(it.path).stem:
                    changed.append((r, before.numbers.get(i, "")))
            for r, number in changed:
                self.table.mark_number_changed(r, number)
        self._set_folder(st.output_dir)
        self._loaded_folder = st.output_dir
        self._from_stamp = st
        self._dirty = self._dirty and keep
        if keep:
            msg = "新しい番号に付け替えました。入力した内容はそのままです。"
            if changed:
                msg += f" 号証が変わった行（{len(changed)}件）を黄色にしました。"
        else:
            msg = f"{len(items)}件の証拠を読み込みました。"
        self.status_message.emit(msg)
        # 一覧から外された証拠の行（singles に残ったもの）のうち、入力があったもの
        lost = [row.item.evidence_number or Path(row.item.path).name for row in singles.values()
                if any(getattr(row.item, k) for k in AI_KEYS)]
        if lost:
            self.show_error("一覧から外した証拠の行は、入力ごと表から消しました：" + "、".join(lost[:10]))
        self.refresh()

    def _restore_group(self, group: Row, new: dict, old_numbers: dict[int, str]) -> list[tuple[int, str]]:
        """まとめた行を新しい番号で戻す。番号が変わった・欠けたら、まとめずに枝番ごとの行に分ける。

        号証が変わった行の（行番号, 前の号証）を返す。
        """
        parts = [replace(p, item=with_values(new[p.entry_id], p.item)) for p in group.parts if p.entry_id in new]
        if len(parts) == len(group.parts) and all(
                old_numbers.get(p.entry_id) == Path(p.item.path).stem for p in parts):
            merged, _differ = schedule.merge_branches([p.item for p in parts])
            self.table.append(replace(group, item=with_values(merged, group.item), parts=parts), DIFFER_TIP)
            return []
        return [(self.table.append(split_part(group, p)[0], COPIED_TIP), old_numbers.get(p.entry_id, ""))
                for p in parts]

    def add_new_rows(self) -> None:
        """同じフォルダに増えたPDFの行だけを足す（入力した行はそのまま）。"""
        rows = [self.table.row_data(r) for r in range(self.table.rowCount())]
        have = {self._key(path) for row in rows for path in row.item.paths}
        items = self._collect(self._loaded_folder)
        if items is None:
            return
        added = [it for it in items if self._key(it.path) not in have]
        with self.table.loading():
            for it in added:
                self.table.append(Row(it))
        self.status_message.emit(f"入力はそのままにして、増えたPDFの行を{len(added)}件足しました。" if added
                                 else "入力はそのままです（増えたPDFはありません）。")
        self.refresh()

    # --- 枝番をまとめる・分ける ---
    def merge_rows(self, rows: list[int]) -> bool:
        """選んだ枝番の行を1行にまとめる。"""
        self.clear_messages()
        try:
            number, differ = self.table.merge_rows(rows)
        except ValueError as exc:
            self.show_error(str(exc))
            return False
        msg = f"{number} の1行にまとめました（ファイル名変換では、PDFを1つに結合します）。"
        if differ:
            msg += " 枝番ごとに中身が違った欄を黄色にしたので、確かめてください。"
        self.status_message.emit(msg)
        return True

    def split_rows(self, rows: list[int]) -> bool:
        """まとめた行を、まとめる前の行に戻す。"""
        self.clear_messages()
        targets = [r for r in rows if self.table.info(r).parts]
        if not targets:
            self.show_error("まとめた行（甲003-1~3 のような行）を選んでください。")
            return False
        msg = "まとめる前の行に戻しました。"
        if self.table.split_rows(targets):
            msg += " まとめた後に入れた中身は各行に写し、黄色にしました。確かめてください。"
        self.status_message.emit(msg)
        return True

    def _on_current_changed(self, row: int, *_) -> None:
        self.preview.set_pdf(self.table.path(row))

    def _toggle_preview(self) -> None:
        show = self.preview.isHidden()
        self.preview.setVisible(show)
        self.preview_button.setText("プレビューを隠す" if show else "プレビューを表示")

    # --- 表の読み書き ---
    def row_path(self, r: int) -> str:
        return self.table.path(r)

    def cell(self, r: int, key: str) -> str:
        return self.table.cell(r, key)

    def set_cell(self, r: int, key: str, value: str) -> None:
        self.table.set_cell(r, key, value)

    def guessed_keys(self, r: int) -> set[str]:
        return self.table.guessed(r) & set(AI_KEYS)

    def items(self) -> list[schedule.EvidenceItem]:
        """書き出す中身（整えて、日付を和暦にしたもの）。"""
        out = []
        for r in range(self.table.rowCount()):
            v = {k: schedule.clean_text(self.cell(r, k)) for k in ("evidence_number", *EDIT_KEYS)}
            v["date"] = to_wareki(v["date"])
            v["form"] = v["form"] if v["form"] in schedule.FORMS else ""
            out.append(schedule.EvidenceItem(path=self.row_path(r), **v))
        return out

    def has_unsaved(self) -> bool:
        return self._dirty

    def unsaved_message(self) -> str:
        return "証拠説明書の入力をまだ書き出していません。"

    # --- AIで読み取る ---
    def ai_target_rows(self) -> list[int]:
        """選んだ行。選んでいなければ標目が空の行すべて。"""
        return self.table.selected_rows() or [r for r in range(self.table.rowCount())
                                              if not self.cell(r, "title").strip()]

    def _update_ai_button(self) -> None:
        ok = self.table.rowCount() > 0 and not self._is_busy() and not self.is_busy()
        # まとめる・分ける：読み取り中に行を組み替えると、結果を返す先の行が変わるため止める
        for b in (self.read_button, self.merge_button, self.split_button):
            b.setEnabled(ok)

    def refresh(self) -> None:
        super().refresh()
        self._update_ai_button()
        self.follow_stamp()
        self.refresh_stale()
        self.run_button.setToolTip("書き出しました。表を直すと、もう一度書き出せます。"
                                   if self.already_written() else "")

    def _read(self) -> None:
        """「PDF読取」。設定の読み取り方（既定はOCR）で読む。"""
        self.clear_messages()
        rows = self.ai_target_rows()
        if not rows:
            self.show_error(NOTHING_TO_READ)
        elif self.settings is not None and self.settings.read_mode == READ_AI:
            self._ask_ai(rows)
        else:
            self.start_local(rows)

    def _ask_ai(self, rows: list[int]) -> None:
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
        cloud_text = self.settings.ocr_text_to_cloud if self.settings is not None else False
        return self._start_reading(rows, self._ai_done, batch.read_fields, provider, model, key,
                                   with_ocr_text=batch.wants_ocr_text(provider, cloud_text))

    def start_local(self, rows: list[int]) -> bool:
        """PCの中で読み取る（AIなし）。"""
        paper = self.settings.paper_remark if self.settings is not None else True
        return self._start_reading(rows, self._local_done, schedule_local.draft_many, paper_remark=paper)

    def _start_reading(self, rows: list[int], on_done, fn, *args, **kwargs) -> bool:
        """rows のPDFを fn で読む。終わったら表に入れる（on_done は状態の文を返す）。読み取り中は表を直せない。"""
        self._cancel.clear()
        job = Job(fn, [self.row_path(r) for r in rows], *args, should_stop=self._cancel.is_set,
                  with_progress=True, **kwargs)

        def done(result) -> None:
            self.cancel_button.hide()
            self.table.set_editable(True)
            with self.table.filling():
                msg = on_done(result, len(rows))
            self.status_message.emit(msg)
            self._update_ai_button()
        started = self.start_job(job, done)
        if started:
            self.cancel_button.show()
            self._update_ai_button()
            self.table.set_editable(False)
        return started

    def _ai_done(self, res: batch.BatchResult, asked: int) -> str:
        by_path = self.table.rows_by_path()
        ok = failed = filled = 0
        reasons = []   # 読み取れなかった詳しい理由（同じものは1回だけ）
        for item in res.items:
            r = by_path.get(item.path)
            if r is None:
                continue
            if item.fields:
                ok += 1
                filled += self._fill_ai_row(r, item)
                continue
            failed += 1
            # 理由は備考の後ろに足す（入力した備考は消さない）
            cur = self.cell(r, "remark").strip()
            if item.error and item.error not in cur:
                self.set_cell(r, "remark", f"{cur}、{item.error}" if cur else item.error)
            if item.detail and item.detail not in reasons:
                reasons.append(item.detail)
        msg = f"{ok}件を読み取り、{filled}欄に入れました（黄色。PDFと見比べてください。手で入れた欄は変えていません）。"
        if failed:
            msg += f" {failed}件は読み取れなかったので、備考に理由を書きました。手で入力してください。"
        left = asked - len(res.items)
        if res.cancelled:
            msg += f" 中止したため、{left}件は読み取っていません。"
        errors = []
        if res.stopped:
            errors.append(res.stopped + (f"（{left}件は読み取っていません）" if left else ""))
        if reasons:
            errors.append("読み取れなかった理由：" + " / ".join(reasons[:3]))
        if errors:
            self.show_error("\n".join(errors))
        return msg

    def _fill_ai_row(self, r: int, item) -> int:
        """AIの結果を、空の欄と黄色のままの欄に入れて黄色にする。
        手で入れた・直した欄は変えない（レビュー H5。読み直しても直したところは消えない）。入れた欄の数を返す。"""
        n = 0
        for k in AI_KEYS:
            v = (item.fields.get(k) or "").strip()
            if v and self.table.fillable(r, k):
                self.set_cell(r, k, v)
                self.table.mark_guess(r, k, AI_GUESS_TIP)
                n += 1
        if self.settings is None or self.settings.paper_remark:
            d = schedule_local.Draft(scanned=item.scanned)
            d.note_scanned()
            self._fill_remark(r, d)
        if self.cell(r, "remark").startswith(FAIL_PREFIX):
            self.set_cell(r, "remark", "")
        return n

    def _local_done(self, results: list[schedule_local.DraftResult], asked: int) -> str:
        by_path = self.table.rows_by_path()
        filled = unsure = failed = 0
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
            for k in AI_KEYS:
                v = getattr(res.draft, k)
                if not v or not self.table.fillable(r, k):
                    continue   # 分からない欄・手で入れた（直した）欄はそのまま
                self.set_cell(r, k, v)
                filled += 1
                if k not in res.draft.sure:
                    self.table.mark_guess(r, k)
                    unsure += 1
                elif k in self.table.guessed(r):
                    self.table.unmark_guess(r, k)
        msg = f"{len(results) - failed}件を読み取り、{filled}欄を埋めました。"
        if unsure:
            msg += f" 黄色の{unsure}欄は確かでないので、PDFと見比べてください。"
        if failed:
            msg += f" {failed}件は読み取れませんでした（備考に理由）。"
        left = asked - len(results)
        if left:
            msg += f" 中止したため、{left}件は読み取っていません。"
        return f"{msg} {LOCAL_DONE_NOTE}"

    def _fill_remark(self, r: int, draft) -> None:
        """備考に「紙を電子化」「R6.3頃作成」を足す（号証の重複の注意など、今ある文は消さない）。"""
        now = self.cell(r, "remark")
        cur = "" if now.strip().startswith(FAIL_PREFIX) else now.strip()
        parts = [p for p in cur.split("、") if p]
        for p in draft.remark.split("、"):
            if p == schedule.PAPER_SCAN_REMARK and self.cell(r, "form") in ("原本", "写し"):
                continue   # 原本・写しで出す行には書かない
            if p and p not in parts:
                parts.append(p)
        new = "、".join(parts)
        if new != now:
            self.set_cell(r, "remark", new)
        note = draft.notes.get("remark", "")
        if note and draft.scanned is False:
            self.table.mark_guess(r, "remark", note)   # データの書類と判断して入れなかった：人に確かめてもらう
        elif note:
            self.table.set_tip(r, "remark", note)

    # --- 書き出し ---
    def _mark_dirty(self) -> None:
        was = self.already_written()
        self._dirty = True
        if was:
            self.refresh()   # 直したので、もう一度書き出せる

    def already_written(self) -> bool:
        """書き出した後、表を直していないか（ボタンを何度も押して同じものを作らない）。"""
        return self._written_once and not self._dirty

    def can_run(self) -> bool:
        return (self.table.rowCount() > 0 and bool(self._loaded_folder)
                and not self.is_stale() and not self.already_written())

    def refresh_stale(self) -> None:
        self.stale_note.set_text(STALE_NOTE if self.evidence is not None and not self.evidence.locked else
                                 "番号が付け直されています。この画面を開き直すと、新しい番号に付け替えます。")
        self.stale_note.setVisible(self.is_stale())

    def run(self) -> None:
        if self.is_stale():
            self.show_error(STALE_NOTE)
            return
        items = self.items()
        folder = self._loaded_folder
        problems = schedule.check_items(items)
        if problems:
            self.show_error("書き出せません。次の行を直してください。\n"
                            + "\n".join(problems[:10]) + and_more(len(problems), 10, "\n"))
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
        rows = range(self.table.rowCount())
        guess = sum(len(self.table.guessed(r) - {"form"}) for r in rows)
        return guess, sum(1 for r in rows for k in AI_KEYS if not self.cell(r, k).strip())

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
