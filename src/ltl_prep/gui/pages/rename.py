"""ファイル名変換の画面。

証拠説明書の（号証, 標目）とフォルダ内のPDFを突き合わせ、提出用のファイル名にそろえた一式を
「元フォルダ名_提出用」へ書き出す（移植元 LTL-Evidence-Filename-Tool app.py の流れを引き継ぐ）。

号証と標目は、証拠説明書ファイル（xlsx / csv / docx）から読み込むか、2列をコピーして貼り付ける。
ファイルから読み込んだ内容も貼り付け欄に入るので、その場で直せる。

番号付与から続けてきたときは、番号付与を解除している間・番号を付け直した後は、古い番号のPDFで
提出用を作らない（レビュー N3）。書き出さない号証（PDFなし・重複）は実行前と結果に必ず出す（M3）。
"""

from __future__ import annotations

import os
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QFontDatabase
from PyQt6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPlainTextEdit,
    QTableWidget, QTableWidgetItem,
)

from ...core import rename
from ...core.rename_input import SUPPORTED_EXTS, parse_pasted, read_records
from .. import theme
from ..widgets import NoteBox, PathPicker, error_label, sub_label
from ..worker import Job
from .base import Page

STATUS_LABEL = {
    rename.STATUS_RENAME: "名前を変える",
    rename.STATUS_MERGE: "結合する",
    rename.STATUS_NO_PDF: "PDFなし",
    rename.STATUS_NOT_IN_TEMPLATE: "対象外",
    rename.STATUS_COLLISION: "重複",
}
# 行の背景：要確認は注意書きの黄、対象外は背景の灰、通常は白（新しい色は増やさない）
STATUS_BG = {
    rename.STATUS_NO_PDF: theme.NOTE_BG,
    rename.STATUS_COLLISION: theme.NOTE_BG,
    rename.STATUS_NOT_IN_TEMPLATE: theme.BG,
}
PLACEHOLDER = (
    "証拠説明書の「号証」「標目」の2列を選んでコピーし、ここに貼り付けます。\n"
    "（例）\n"
    "甲1\t賃貸借契約書\n"
    "甲1の2\t重要事項説明書\n"
    "甲3-1~2\t写真"
)
MAX_ERRORS_SHOWN = 10
EDITED_TIP = "証拠説明書の標目と違います。提出する証拠説明書も同じに直してください。"
DONE_TIP = "書き出しました。フォルダ・号証・標目を変えると、もう一度書き出せます。"
STALE_NOTE = ("番号付与を解除しているか、番号を付け直しました。古い番号のPDFで提出用を作らないよう、"
              "書き出しを止めています。番号を付け、証拠説明書を書き出し直してから進んでください。")


def records_to_text(records: list[tuple[str, str]]) -> str:
    """読み込んだ（号証, 標目）を貼り付け欄の形（タブ区切り）にする。"""
    return "\n".join(f"{k}\t{h}" for k, h in records)


def plan_label(p: rename.Plan) -> str:
    if p.kosho:   # ファイル名と同じ「甲002」「甲002-1」の形で出す
        k = p.kosho
        return f"{k.seibetsu}{k.kigou}{k.number:03d}" + (f"-{k.branch}" if k.branch is not None else "")
    if p.status == rename.STATUS_MERGE and p.new_name:
        return Path(p.new_name).stem.split(" ")[0]   # 範囲（甲001-1~2）
    return ""


class RenamePage(Page):
    TITLE = "ファイル名変換"
    LEAD = ("完成した証拠説明書をもとに、提出用のファイル名にそろえたPDF一式を作ります。"
            "元のフォルダは変更せず、新しい「提出用」フォルダに書き出します。")
    RUN_LABEL = "提出用に書き出す"
    BODY_EXPANDS = True

    def build_body(self) -> None:
        self.plans: list[rename.Plan] = []
        self.evidence = self.context.get("evidence")
        self._from_stamp = None        # 番号付与から続けてきたとき、その番号付けの記録
        self._loaded_records: list = []
        self._loaded_sig: tuple = ()   # 読み込んだ証拠説明書の大きさと更新日時（直されたら読み直す）
        self._written_key = None       # 書き出したときの入力（同じ入力のまま何度も書き出さない）
        self._filling_table = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh_preview)

        row1 = QHBoxLayout()
        lb = QLabel("PDFのフォルダ")
        lb.setFixedWidth(110)
        row1.addWidget(lb)
        self.folder = PathPicker("folder")
        self.folder.changed.connect(self._on_folder_changed)
        row1.addWidget(self.folder, 1)
        self.body.addLayout(row1)
        self.folder_warn = error_label()
        self.folder_warn.hide()
        self.body.addWidget(self.folder_warn)
        self.stale_note = NoteBox(STALE_NOTE)
        self.stale_note.hide()
        self.body.addWidget(self.stale_note)

        row2 = QHBoxLayout()
        lb2 = QLabel("証拠説明書")
        lb2.setFixedWidth(110)
        row2.addWidget(lb2)
        self.schedule_file = PathPicker(
            "file", exts=SUPPORTED_EXTS,
            placeholder="証拠説明書（" + " / ".join(SUPPORTED_EXTS) + "）をドラッグ、または「参照」で選択")
        self.schedule_file.changed.connect(self._on_file_changed)
        row2.addWidget(self.schedule_file, 1)
        self.body.addLayout(row2)

        self.body.addWidget(NoteBox(
            "証拠説明書を選ぶと、号証と標目が下の欄に入ります。2列をコピーして直接貼り付けることもできます。"
            "欄の中身や、下の表の標目はその場で直せます。\n"
            "枝番のファイル（甲001-1・甲001-2）は、証拠説明書の号証が「甲001-1~2」なら1つのPDFに結合します。"))

        self.text = QPlainTextEdit()
        self.text.setPlaceholderText(PLACEHOLDER)
        self.text.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.text.setMaximumHeight(130)
        self.text.setTabChangesFocus(False)
        self.text.textChanged.connect(self._timer.start)
        self.body.addWidget(self.text)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["号証", "標目", "今のファイル名", "→ 新しいファイル名", "状態"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                   | QAbstractItemView.EditTrigger.EditKeyPressed
                                   | QAbstractItemView.EditTrigger.AnyKeyPressed)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.itemChanged.connect(self._on_table_edited)
        hh = self.table.horizontalHeader()
        for i, w in enumerate((90, 160, 0, 0, 100)):
            if w:
                self.table.setColumnWidth(i, w)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.body.addWidget(self.table, 1)

        self.summary = sub_label()
        self.body.addWidget(self.summary)

    # --- 入力 ---
    def accept_input(self, folder: str, schedule_file: str = "") -> None:
        self.folder.set_path(folder)
        if schedule_file:
            if self.schedule_file.path() and Path(schedule_file) == Path(self.schedule_file.path()):
                self._on_file_changed(self.schedule_file.path())   # 同じファイルでも読み直す
            else:
                self.schedule_file.set_path(schedule_file)

    def _on_folder_changed(self, folder: str) -> None:
        self.clear_messages()
        # 番号付与の出力なら、その番号付けを覚える（解除・付け直しの後は書き出させない）
        self._from_stamp = (self.evidence.stamp if self.evidence is not None
                            and self.evidence.is_stamp_dir(folder) else None)
        self.folder_warn.hide()
        if folder:
            total, readable = rename.folder_pdf_stats(folder)
            if total == 0:
                self.folder_warn.setText("このフォルダにはPDFがありません。フォルダの選び間違いか、"
                                         "PDFがさらに下のフォルダに入っている可能性があります。")
                self.folder_warn.show()
            elif readable == 0:
                self.folder_warn.setText(f"このフォルダのPDF（{total}件）は、どれもファイル名から号証を読めません。"
                                         "まだ番号を付けていなければ、先に「証拠番号付与」で付けてください。")
                self.folder_warn.show()
        self.refresh_preview()

    def _on_file_changed(self, path: str) -> None:
        self.clear_messages()
        if not path:
            return
        edited = parse_pasted(self.text.toPlainText()) != self._loaded_records and self.text.toPlainText().strip()
        if edited:
            ans = QMessageBox.question(self, self.TITLE,
                                       "欄の中身を直しています。証拠説明書を読み直すと、直した中身は消えます。読み直しますか？")
            if ans != QMessageBox.StandardButton.Yes:
                return
        try:
            records = read_records(path)
        except Exception as exc:  # noqa: BLE001 — 壊れたファイル・未対応の中身
            msg = str(exc) if isinstance(exc, ValueError) else "このファイルを読み込めませんでした。"
            self.show_error(f"証拠説明書を読み込めませんでした：{msg}")
            return
        if not records:
            self.show_error("この証拠説明書から号証を読み取れませんでした。号証と標目の2列をコピーして貼り付けてください。")
            return
        self.text.setPlainText(records_to_text(records))
        self._loaded_records = parse_pasted(self.text.toPlainText())
        try:
            st = os.stat(path)
            self._loaded_sig = (path, st.st_size, st.st_mtime_ns)
        except OSError:
            self._loaded_sig = ()
        self._timer.stop()
        self.refresh_preview()
        self.status_message.emit(f"証拠説明書から{len(records)}行を読み込みました。")

    # --- プレビュー ---
    def refresh_preview(self) -> None:
        self.plans = []
        folder = self.folder.path()
        records = parse_pasted(self.text.toPlainText())
        if not (folder and records):
            self.table.setRowCount(0)
            if folder or self.text.toPlainText().strip():
                self.summary.setText("PDFのフォルダと、号証・標目の両方がそろうと、ここに変換の予定を表示します。")
            else:
                self.summary.setText("")
            self.refresh()
            return
        try:
            self.plans = rename.build_plan(folder, records)
        except Exception as exc:  # noqa: BLE001 — 入力のたびに呼ぶので、ここで落とさない
            self.plans = []
            self.table.setRowCount(0)
            self.summary.setText("")
            msg = str(exc) if isinstance(exc, (ValueError, OSError)) else type(exc).__name__
            self.show_error(f"変換の予定を作れませんでした：{msg}")
            self.refresh()
            return
        self._fill_table()
        self.refresh()

    def edited_rows(self) -> list[int]:
        """標目を、読み込んだ証拠説明書と違うものに直した records の位置。"""
        if not self._loaded_records:
            return []
        now = parse_pasted(self.text.toPlainText())
        return [i for i, (a, b) in enumerate(zip(now, self._loaded_records)) if a[0] == b[0] and a[1] != b[1]]

    def _on_table_edited(self, item) -> None:
        """表の標目を直したら、号証・標目の欄の同じ行を直す（欄が中身のもとなので、そこから作り直す）。"""
        if self._filling_table or item is None or item.column() != 1:
            return
        r = item.row()
        if not (0 <= r < len(self.plans)) or self.plans[r].record is None:
            return
        new = " ".join(item.text().split())
        recs = parse_pasted(self.text.toPlainText())
        i = self.plans[r].record
        if i >= len(recs) or not new or recs[i][1] == new:
            QTimer.singleShot(0, self._fill_table)   # 空にした・変わらないときは元に戻す
            return
        recs[i] = (recs[i][0], new)
        self.text.blockSignals(True)
        self.text.setPlainText(records_to_text(recs))
        self.text.blockSignals(False)
        QTimer.singleShot(0, lambda: self._after_title_edit(r))

    def _after_title_edit(self, r: int) -> None:
        self.refresh_preview()
        if r < self.table.rowCount():
            self.table.setCurrentCell(r, 1)

    def _fill_table(self) -> None:
        self._filling_table = True
        try:
            self._fill_table_rows()
        finally:
            self._filling_table = False

    def _fill_table_rows(self) -> None:
        self.table.setRowCount(len(self.plans))
        counts = {s: 0 for s in STATUS_LABEL}
        edited = set(self.edited_rows())
        for r, p in enumerate(self.plans):
            counts[p.status] = counts.get(p.status, 0) + 1
            cells = [plan_label(p), p.hyoumoku or "", p.current_name or "", p.new_name or "",
                     STATUS_LABEL.get(p.status, p.status)]
            bg = STATUS_BG.get(p.status)
            for c, text in enumerate(cells):
                it = QTableWidgetItem(text)
                it.setToolTip(text)
                if bg:
                    it.setBackground(QColor(bg))
                if c == 4 and p.status in rename.WARN_STATUSES:
                    it.setForeground(QColor(theme.ERROR))
                if c != 1 or p.record is None:   # 直せるのは標目だけ
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                elif p.record in edited:
                    it.setBackground(QColor(theme.NOTE_BG))
                    it.setToolTip(EDITED_TIP)
                self.table.setItem(r, c, it)
        n_out = counts[rename.STATUS_RENAME] + counts[rename.STATUS_MERGE]
        n_warn = counts[rename.STATUS_NO_PDF] + counts[rename.STATUS_COLLISION]
        parts = [f"書き出し {n_out}件（名前を変える {counts[rename.STATUS_RENAME]}・結合 {counts[rename.STATUS_MERGE]}）"]
        if n_warn:
            parts.append(f"要確認 {n_warn}件（黄色の行。この行は書き出しません）")
        if counts[rename.STATUS_NOT_IN_TEMPLATE]:
            parts.append(f"対象外 {counts[rename.STATUS_NOT_IN_TEMPLATE]}件（証拠説明書にない号証のPDF）")
        if edited:
            parts.append(f"証拠説明書と違う標目 {len(edited)}件（黄色の標目）")
        self.summary.setText(" ／ ".join(parts))

    # --- 実行 ---
    def is_stale(self) -> bool:
        if self.evidence is None or self._from_stamp is None:
            return False
        return not self.evidence.locked or self.evidence.stamp is not self._from_stamp

    def refresh(self) -> None:
        super().refresh()
        if hasattr(self, "stale_note"):
            self.stale_note.setVisible(self.is_stale())
            self.refresh_run_tip()

    def _input_key(self) -> tuple:
        return (self.folder.path(), self.text.toPlainText(), self._loaded_sig)

    def already_written(self) -> bool:
        """同じ入力のまま、もう書き出したか（ボタンを何度も押して同じ一式を作らない）。"""
        return self._written_key is not None and self._written_key == self._input_key()

    def can_run(self) -> bool:
        return (any(p.will_output for p in getattr(self, "plans", [])) and not self.is_stale()
                and not self.already_written())

    def refresh_run_tip(self) -> None:
        self.run_button.setToolTip(DONE_TIP if self.already_written() else "")

    def _schedule_changed(self) -> bool:
        """読み込んだ証拠説明書が、その後で保存し直されたか。"""
        if not self._loaded_sig:
            return False
        path, size, mtime = self._loaded_sig
        try:
            st = os.stat(path)
        except OSError:
            return False
        return (st.st_size, st.st_mtime_ns) != (size, mtime)

    def skipped_plans(self) -> list:
        return [p for p in self.plans if p.status in (rename.STATUS_NO_PDF, rename.STATUS_COLLISION)]

    def run(self) -> None:
        if self.is_stale():
            self.show_error(STALE_NOTE)
            return
        if self._schedule_changed():
            ans = QMessageBox.question(self, self.TITLE, "読み込んだ後で、証拠説明書が保存し直されています。"
                                       "読み直してから書き出しますか？（「いいえ」でやめます）")
            if ans == QMessageBox.StandardButton.Yes:
                self._loaded_records = parse_pasted(self.text.toPlainText())   # 直した欄の確認はしない
                self._on_file_changed(self.schedule_file.path())
            return
        edited = self.edited_rows()
        if edited:
            ans = QMessageBox.question(
                self, self.TITLE,
                f"表で直した標目が{len(edited)}件あり、証拠説明書の標目と違います。"
                "提出する証拠説明書も同じに直してください。このまま書き出しますか？")
            if ans != QMessageBox.StandardButton.Yes:
                return
        skipped = self.skipped_plans()
        if skipped:
            ans = QMessageBox.question(
                self, self.TITLE,
                f"次の{len(skipped)}件は書き出しません（提出用に入りません）。このまま書き出しますか？\n\n"
                + "\n".join(f"・{plan_label(p) or p.current_name or '？'}：{STATUS_LABEL.get(p.status, p.status)}"
                            for p in skipped[:MAX_ERRORS_SHOWN]))
            if ans != QMessageBox.StandardButton.Yes:
                return
        extras: list[tuple[str, list[str]]] = []
        for p in self.plans:
            if not p.will_output:
                continue
            for path in (p.source_paths or [p.current_path]):
                found = rename.pdf_extras(path) if path else []
                if found:
                    extras.append((Path(path).name, found))
        strip = False
        if extras:
            choice = self.ask_extras(extras)
            if choice is None:
                return
            strip = choice
        self.start_job(Job(rename.execute, list(self.plans), self.folder.path(), strip), self._done)

    def ask_extras(self, extras: list[tuple[str, list[str]]]) -> bool | None:
        """見えにくい中身を持つPDFを知らせる。戻り値: True＝作成者などの情報とJavaScript・自動の動作を消す、False＝そのまま、None＝やめる。"""
        lines = [f"・{name}：{'・'.join(kinds)}" for name, kinds in extras[:MAX_ERRORS_SHOWN]]
        if len(extras) > MAX_ERRORS_SHOWN:
            lines.append(f"…ほか{len(extras) - MAX_ERRORS_SHOWN}件")
        box = QMessageBox(self)
        box.setWindowTitle("提出前の確認")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText("次のPDFは、画面では見えにくい中身を持っています。そのまま裁判所と相手方に渡ります。\n\n"
                    + "\n".join(lines)
                    + "\n\n「作成者などの情報を消す」を選ぶと、作成者・タイトルなどの情報と、JavaScript・自動の動作を消して"
                      "書き出します（注釈・添付ファイルは証拠の一部なので消しません。必要なら元のPDFを直してください）。")
        strip_b = box.addButton("作成者などの情報を消す", QMessageBox.ButtonRole.AcceptRole)
        keep_b = box.addButton("そのまま書き出す", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("やめる", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(strip_b)
        box.exec()
        clicked = box.clickedButton()
        if clicked is strip_b:
            return True
        if clicked is keep_b:
            return False
        return None

    def _done(self, res) -> None:
        results, out_dir = res
        ok = [p for p, succeeded, _m in results if succeeded]
        failed = [(p, m) for p, succeeded, m in results if not succeeded]
        if self.evidence is not None and self._from_stamp is not None:
            self.evidence.register_output(out_dir)   # 番号を付け直したら旧版へ移す
        if ok:
            self._written_key = self._input_key()
            self.refresh()
        self.show_result(f"提出用に{len(ok)}件を書き出しました。出力先：{out_dir}", out_dir if ok else None)
        lines = []
        skipped = self.skipped_plans()
        if skipped:   # 書き出さなかった号証は必ず出す（欠けたまま完成に見せない。レビュー M3）
            lines.append("書き出していない号証：" + "、".join(
                f"{plan_label(p) or p.current_name or '？'}（{STATUS_LABEL.get(p.status, p.status)}）"
                for p in skipped[:MAX_ERRORS_SHOWN]) + (f" ほか{len(skipped) - MAX_ERRORS_SHOWN}件"
                                                        if len(skipped) > MAX_ERRORS_SHOWN else ""))
        if failed:
            lines.append(f"{len(failed)}件は書き出せませんでした：")
            lines += [f"・{p.current_name or p.new_name}：{m}" for p, m in failed[:MAX_ERRORS_SHOWN]]
            if len(failed) > MAX_ERRORS_SHOWN:
                lines.append(f"…ほか{len(failed) - MAX_ERRORS_SHOWN}件")
        if lines:
            self.show_error("\n".join(lines))

    def shutdown(self) -> None:
        self._timer.stop()
