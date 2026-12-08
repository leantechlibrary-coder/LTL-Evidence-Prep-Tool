"""4. ファイル名変換の画面。

証拠説明書の（号証, 標目）とフォルダ内のPDFを突き合わせ、提出用のファイル名にそろえた一式を
「元フォルダ名_提出用」へ書き出す（移植元 LTL-Evidence-Filename-Tool app.py の流れを引き継ぐ）。

号証と標目は、証拠説明書ファイル（xlsx / csv / docx）から読み込むか、2列をコピーして貼り付ける。
ファイルから読み込んだ内容も貼り付け欄に入るので、その場で直せる。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QTimer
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
    TITLE = "4. ファイル名変換"
    LEAD = ("完成した証拠説明書をもとに、提出用のファイル名にそろえたPDF一式を作ります。"
            "元のフォルダは変更せず、新しい「提出用」フォルダに書き出します。")
    RUN_LABEL = "提出用に書き出す"
    BODY_EXPANDS = True

    def build_body(self) -> None:
        self.plans: list[rename.Plan] = []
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
            "欄の中身はその場で直せます。\n"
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
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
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
        self.folder_warn.hide()
        if folder:
            total, readable = rename.folder_pdf_stats(folder)
            if total == 0:
                self.folder_warn.setText("このフォルダにはPDFがありません。フォルダの選び間違いか、"
                                         "PDFがさらに下のフォルダに入っている可能性があります。")
                self.folder_warn.show()
            elif readable == 0:
                self.folder_warn.setText(f"このフォルダのPDF（{total}件）は、どれもファイル名から号証を読めません。"
                                         "まだ番号を付けていなければ、先に「2. 証拠番号付与」で付けてください。")
                self.folder_warn.show()
        self.refresh_preview()

    def _on_file_changed(self, path: str) -> None:
        self.clear_messages()
        if not path:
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

    def _fill_table(self) -> None:
        self.table.setRowCount(len(self.plans))
        counts = {s: 0 for s in STATUS_LABEL}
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
                self.table.setItem(r, c, it)
        n_out = counts[rename.STATUS_RENAME] + counts[rename.STATUS_MERGE]
        n_warn = counts[rename.STATUS_NO_PDF] + counts[rename.STATUS_COLLISION]
        parts = [f"書き出し {n_out}件（名前を変える {counts[rename.STATUS_RENAME]}・結合 {counts[rename.STATUS_MERGE]}）"]
        if n_warn:
            parts.append(f"要確認 {n_warn}件（黄色の行。この行は書き出しません）")
        if counts[rename.STATUS_NOT_IN_TEMPLATE]:
            parts.append(f"対象外 {counts[rename.STATUS_NOT_IN_TEMPLATE]}件（証拠説明書にない号証のPDF）")
        self.summary.setText(" ／ ".join(parts))

    # --- 実行 ---
    def can_run(self) -> bool:
        return any(p.will_output for p in getattr(self, "plans", []))

    def run(self) -> None:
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
        """見えにくい中身を持つPDFを知らせる。戻り値: True＝作成者などの情報を消す、False＝そのまま、None＝やめる。"""
        lines = [f"・{name}：{'・'.join(kinds)}" for name, kinds in extras[:MAX_ERRORS_SHOWN]]
        if len(extras) > MAX_ERRORS_SHOWN:
            lines.append(f"…ほか{len(extras) - MAX_ERRORS_SHOWN}件")
        box = QMessageBox(self)
        box.setWindowTitle("提出前の確認")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText("次のPDFは、画面では見えにくい中身を持っています。そのまま裁判所と相手方に渡ります。\n\n"
                    + "\n".join(lines)
                    + "\n\n「作成者などの情報を消す」を選ぶと、作成者・タイトルなどの情報だけを消して書き出します"
                      "（注釈・添付ファイルは証拠の一部なので消しません。必要なら元のPDFを直してください）。")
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
        self.show_result(f"提出用に{len(ok)}件を書き出しました。出力先：{out_dir}", out_dir if ok else None)
        if failed:
            lines = [f"・{p.current_name or p.new_name}：{m}" for p, m in failed[:MAX_ERRORS_SHOWN]]
            if len(failed) > MAX_ERRORS_SHOWN:
                lines.append(f"…ほか{len(failed) - MAX_ERRORS_SHOWN}件")
            self.show_error(f"{len(failed)}件は書き出せませんでした：\n" + "\n".join(lines))

    def shutdown(self) -> None:
        self._timer.stop()
