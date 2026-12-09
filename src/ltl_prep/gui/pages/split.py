"""PDF分割の画面（証拠一覧からの寄り道）。

証拠番号付与の一覧で1件を選んで「分割する」を押すと、ここに開く。
縮小表示を並べ、新しいファイルの先頭にしたいページをクリックして区切る。
書き出しが通ったら、分けたファイルを一覧の元の位置に入れて一覧へ戻る（ほかの件の並び・枝番・回転は変えない）。
区切りかけは一覧のその件に残るので、ほかの画面へ移っても失わない。
元のPDFは変更しない。出力は作業フォルダの 1_分割 に新しい名前で書く。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QMessageBox, QPushButton, QSlider

from ...core import evidence_set as es
from ...core import split
from ..thumbs import RENDER_WIDTH, PageGrid
from ..widgets import NoteBox, sub_label
from ..worker import Job
from .base import Page

MAX_RANGES_SHOWN = 8   # 要約に並べる範囲の数。超えた分は「ほかN件」


def describe_ranges(ranges: list[tuple[int, int]]) -> str:
    """分け方の要約。ranges は0始まり・両端含む。"""
    def one(a: int, b: int) -> str:
        return f"{a + 1}" if a == b else f"{a + 1}〜{b + 1}"
    shown = " / ".join(one(a, b) for a, b in ranges[:MAX_RANGES_SHOWN])
    rest = len(ranges) - MAX_RANGES_SHOWN
    if rest > 0:
        shown += f" …ほか{rest}件"
    return f"{len(ranges)}個のファイルに分けます：{shown}（ページ）"


class SplitPage(Page):
    TITLE = "PDF分割"
    LEAD = ("スキャンした束を、証拠ごとのPDFに分けます。分けたファイルは、一覧の元の位置に入ります。"
            "元のPDFは変更しません。")
    RUN_LABEL = "分割して一覧に戻る"
    BACK_LABEL = "やめる"
    BODY_EXPANDS = True

    detour_finished = pyqtSignal(str)   # 一覧へ戻る（結果の文。やめたときは ""）

    def build_body(self) -> None:
        self.evidence: es.EvidenceSet | None = self.context.get("evidence")
        self.entry_id: int | None = None
        self.group: int | None = None     # 分割のやり直しのとき、やり直す分割の番号
        self.source_path = ""
        self._loading = False
        self._run_marks: tuple[int, ...] = ()

        self.body.addWidget(NoteBox(
            "新しいファイルの先頭にしたいページをクリックすると、そこで区切ります（もう一度クリックで解除）。\n"
            "枝番を付ける証拠は、枝番ごとに分けてください。"))

        row = QHBoxLayout()
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(self.summary, 1)
        row.addWidget(sub_label("表示の大きさ"))
        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(80, RENDER_WIDTH)
        self.size_slider.setValue(160)
        self.size_slider.setFixedWidth(140)
        self.size_slider.setAccessibleName("縮小表示の大きさ")
        row.addWidget(self.size_slider)
        self.clear_button = QPushButton("区切りをすべて解除")
        self.clear_button.clicked.connect(lambda: self.grid.clear_marks())
        row.addWidget(self.clear_button)
        self.body.addLayout(row)

        self.grid = PageGrid()
        self.grid.setAcceptDrops(False)
        self.grid.viewport().setAcceptDrops(False)
        self.grid.marks_changed.connect(self._on_marks_changed)
        self.grid.load_failed.connect(self.show_error)
        self.size_slider.valueChanged.connect(self.grid.set_thumb_width)
        self.grid.set_thumb_width(self.size_slider.value())
        self.body.addWidget(self.grid, 1)

        self._on_marks_changed()

    # --- 一覧の1件を開く・閉じる ---
    def is_open(self) -> bool:
        return self.entry_id is not None

    def open_entry(self, entry_id: int, path: str, starts=(), group: int | None = None) -> bool:
        """一覧の1件を開く。starts は前回の区切り・区切りかけ。group は分割のやり直し。"""
        self.clear_messages()
        try:
            sizes = split.inspect_pdf(path)
        except ValueError as exc:
            self.show_error(str(exc))
            return False
        self.entry_id, self.group, self.source_path = entry_id, group, path
        self._loading = True
        try:
            self.grid.load(path, sizes)
            self.grid.set_marks(starts)
        finally:
            self._loading = False
        self._update_title()
        self._on_marks_changed()
        self.status_message.emit(f"{len(sizes)}ページのPDFを開きました。")
        return True

    def close_entry(self) -> None:
        self.entry_id = self.group = None
        self.source_path = ""
        self._loading = True
        try:
            self.grid.unload()
        finally:
            self._loading = False
        self._update_title()
        self._on_marks_changed()

    def _update_title(self) -> None:
        if not self.is_open():
            self.title_label.setText(self.TITLE)
            return
        what = "分割のやり直し" if self.group is not None else "PDF分割"
        self.title_label.setText(f"{what}：{Path(self.source_path).name}")

    def on_back(self) -> None:
        """やめる：区切りかけを捨てて一覧へ戻る（確かめてから）。"""
        if self.is_busy():
            return
        if self.is_open() and self.grid.marks and self._draft_differs():
            ans = QMessageBox.question(self, "PDF分割", "付けた区切りを捨てて、一覧に戻りますか？")
            if ans != QMessageBox.StandardButton.Yes:
                return
        if self.evidence is not None and self.entry_id is not None:
            self.evidence.set_draft(self.entry_id, None)
        self.close_entry()
        self.detour_finished.emit("")

    def _draft_differs(self) -> bool:
        """前回の区切り（やり直しのとき）と違う区切りか。"""
        return tuple(sorted(self.grid.marks)) != self._committed_starts()

    def _committed_starts(self) -> tuple[int, ...]:
        if self.group is None or self.evidence is None:
            return ()
        e = next((x for x in self.evidence.entries
                  if x.split_from and x.split_from.group == self.group), None)
        return e.split_from.starts if e else ()

    # --- 区切り ---
    def current_ranges(self) -> list[tuple[int, int]]:
        n = self.grid.page_count()
        if n < 1:
            return []
        return split.compute_ranges(n, sorted(self.grid.marks))

    def _on_marks_changed(self) -> None:
        n = self.grid.page_count()
        self.clear_button.setEnabled(bool(self.grid.marks))
        if n == 0:
            self.summary.setText("証拠番号付与の一覧で証拠を選び、「分割する」を押すと、ここにページが出ます。"
                                 if not self.is_open() else "")
        elif not self.grid.marks:
            self.summary.setText(f"全{n}ページ。まだ区切りがありません。")
        else:
            self.summary.setText(describe_ranges(self.current_ranges()))
        if not self._loading and self.evidence is not None and self.entry_id is not None:
            draft = None
            if self._draft_differs():
                draft = es.Draft(es.DRAFT_SPLIT, starts=tuple(sorted(self.grid.marks)), group=self.group)
            self.evidence.set_draft(self.entry_id, draft)
        self.refresh()

    # --- 実行 ---
    def can_run(self) -> bool:
        if not (self.is_open() and self.grid.page_count() > 0 and self.grid.marks):
            return False
        return self.evidence is None or not self.evidence.locked

    def refresh(self) -> None:
        super().refresh()
        if hasattr(self, "clear_button"):
            self.clear_button.setEnabled(not self.is_busy() and bool(self.grid.marks))

    def run(self) -> None:
        if self.evidence is None:
            return
        if self.group is not None:
            losses = self.evidence.split_losses(self.group, self.current_ranges())
            if losses:
                ans = QMessageBox.question(
                    self, "PDF分割",
                    "区切りを変えると、次の証拠の作業は消えます（出力は作業フォルダの「旧版」に残ります）。\n\n"
                    + "\n".join("・" + x for x in losses) + "\n\n分割し直しますか？")
                if ans != QMessageBox.StandardButton.Yes:
                    return
        try:
            work = self.evidence.ensure_work_dir()
        except (OSError, ValueError) as exc:
            self.show_error(f"作業フォルダを作れませんでした：{exc}")
            return
        self._run_marks = tuple(sorted(self.grid.marks))
        self.start_job(Job(split.split_pdf, self.source_path, list(self._run_marks), str(work)), self._done)

    def _done(self, result: split.SplitResult) -> None:
        if tuple(sorted(self.grid.marks)) != self._run_marks or self.evidence is None:
            # 書き出しを始めた後に区切りが変わった（レビュー H1）。食い違ったまま一覧に入れない
            self.show_error("書き出しの間に区切りが変わったため、一覧には入れていません。"
                            "区切りを確かめて、もう一度「分割して一覧に戻る」を押してください。")
            return
        files = [str(Path(result.output_dir) / f) for f in result.files]
        try:
            self.evidence.commit_split(self.entry_id, self._run_marks, files, result.ranges,
                                       redo_group=self.group)
        except (ValueError, es.LockedError) as exc:
            self.show_error(str(exc))
            return
        msg = f"{len(files)}個のファイルに分けて、一覧の元の位置に入れました。"
        if self.evidence.retire_errors:
            msg += " 旧版に移せなかったもの：" + "、".join(self.evidence.retire_errors)
        self.close_entry()
        self.detour_finished.emit(msg)

    def shutdown(self) -> None:
        self.grid.stop_loading()
