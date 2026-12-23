"""各画面の共通の枠。

見出し・説明 → 本文（各画面が中身を入れる）→ 結果欄 → 実行ボタン、の並びにそろえる。
処理が終わったら結果欄に出力先を出し、次の段階へその出力を渡せるようにする。

結果欄・エラー・実行ボタンはスクロールする本文の外（画面の下端）に固定する。
本文が長くても「次の段階へ進む」ボタンが隠れないようにするため。
結果が出ている間は「進む」ボタンを緑にし、実行ボタンは通常の見た目に下げる
（緑のボタンを常に1つにして、次に押すものを迷わせない）。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QAbstractSlider, QAbstractSpinBox, QComboBox, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
    QVBoxLayout, QWidget,
)

# 処理中に止める入力部品の種類（レビュー H1：処理中に足した入力が出力に入らないまま進むのを防ぐ）
INPUT_TYPES = (QAbstractButton, QAbstractItemView, QAbstractSpinBox, QAbstractSlider, QComboBox,
               QLineEdit, QPlainTextEdit)

from .. import error_details
from ..widgets import error_label, primary_button, sub_label
from ..worker import Job, JobRunner


class Page(QWidget):
    """1つの機能の画面。

    サブクラスで設定するもの:
      TITLE, LEAD     見出しと説明
      RUN_LABEL       実行ボタンの文言（空なら実行ボタンを出さない）
      NEXT_LABEL      結果欄の「次へ」ボタンの文言（空なら出さない）
      BACK_LABEL      実行ボタンの左に置く2つ目のボタンの文言（空なら出さない。on_back() を呼ぶ）
      build_body()    本文の部品を self.body に足す
      run()           実行ボタンが押されたときの処理
      accept_input()  前の段階から出力フォルダを受け取る
    """

    TITLE = ""
    LEAD = ""
    RUN_LABEL = ""
    NEXT_LABEL = ""
    BACK_LABEL = ""
    BODY_EXPANDS = False   # True なら本文を画面の高さいっぱいに広げる（一覧を置く画面）

    forward_requested = pyqtSignal(str, str)   # 次の段階へ渡すフォルダ, 証拠説明書ファイル（なければ ""）
    open_settings = pyqtSignal()               # 設定画面を開く
    status_message = pyqtSignal(str)      # ステータスバーへの表示

    def __init__(self, parent: QWidget | None = None, context: dict | None = None):
        super().__init__(parent)
        self.setObjectName("pageArea")
        self.context = context or {}   # 画面どうしで共有するもの（keys: KeyStore, settings: AppSettings）
        self._last_output = ""
        self._forward_folder = ""
        self._forward_extra = ""
        self.runner: JobRunner | None = None   # メイン画面が設定する
        self._busy = False
        self._locked_inputs: list[QWidget] = []

        # 部品は、置き場所（レイアウト）に入れてから表示・非表示を決める。親のない部品を表示すると
        # Qt はそれを独立した小さな窓として出してしまう（起動時に窓が重なって見えた原因。2026-12-11）
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        self._inner = inner
        inner.setObjectName("pageArea")
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)

        lay = QVBoxLayout(inner)
        lay.setContentsMargins(28, 22, 28, 16)
        lay.setSpacing(12)

        self.title_label = QLabel(self.TITLE)
        self.title_label.setObjectName("pageTitle")
        lay.addWidget(self.title_label)
        self.lead_label = sub_label(self.LEAD)
        lay.addWidget(self.lead_label)
        self.lead_label.setVisible(bool(self.LEAD))

        self.body = QVBoxLayout()
        self.body.setSpacing(10)
        if self.BODY_EXPANDS:
            lay.addLayout(self.body, 1)
        else:
            lay.addLayout(self.body)
            lay.addStretch(1)

        # 結果欄とエラー（スクロールの外、画面の下端に固定。処理が終わるまで隠す）
        self.bottom_area = QWidget()
        self.bottom_area.setObjectName("pageArea")
        bottom = QVBoxLayout(self.bottom_area)
        bottom.setContentsMargins(28, 8, 28, 10)
        bottom.setSpacing(6)
        self.result_panel = QFrame()
        self.result_panel.setObjectName("panel")
        rp = QHBoxLayout(self.result_panel)
        rp.setContentsMargins(12, 8, 12, 8)
        self.result_label = QLabel()
        self.result_label.setWordWrap(True)
        self.result_label.setTextFormat(Qt.TextFormat.PlainText)
        self.open_button = QPushButton("出力フォルダを開く")
        self.open_button.clicked.connect(self._open_output)
        self.next_button = primary_button(f"{self.NEXT_LABEL}  →" if self.NEXT_LABEL else "")
        self.next_button.clicked.connect(self._forward)
        rp.addWidget(self.result_label, 1)
        rp.addWidget(self.open_button)
        rp.addWidget(self.next_button)
        self.next_button.setVisible(bool(self.NEXT_LABEL))
        self.result_panel.hide()
        bottom.addWidget(self.result_panel)

        self.error = error_label()
        self.error.hide()
        bottom.addWidget(self.error)
        self._details = ""   # 今出している想定外のエラーの詳細
        self.copy_button = QPushButton()   # 想定外のエラーのときだけ出す
        self.copy_button.setToolTip(error_details.COPY_TIP)
        self.copy_button.clicked.connect(lambda: error_details.copy(self._details, self.copy_button))
        self.copy_button.hide()
        bottom.addWidget(self.copy_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.bottom_area.hide()   # 結果もエラーもないときは場所を取らない
        outer.addWidget(self.bottom_area)

        # 下部の操作列
        footer = QFrame()
        footer.setObjectName("footer")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(28, 10, 28, 10)
        self.progress = QProgressBar()
        self.progress.hide()
        fl.addWidget(self.progress, 1)
        fl.addStretch(0)
        self.back_button = QPushButton(self.BACK_LABEL or "戻る")
        self.back_button.clicked.connect(self.on_back)
        fl.addWidget(self.back_button)
        self.back_button.setVisible(bool(self.BACK_LABEL))
        self.run_button = primary_button(self.RUN_LABEL or "実行")
        self.run_button.clicked.connect(self._on_run_clicked)
        fl.addWidget(self.run_button)
        self.run_button.setVisible(bool(self.RUN_LABEL))
        outer.addWidget(footer)
        footer.setVisible(bool(self.RUN_LABEL))

        self.build_body()
        self.refresh()

    # --- サブクラスが実装するもの ---
    def build_body(self) -> None:
        pass

    def can_run(self) -> bool:
        return False

    def run(self) -> None:
        pass

    def accept_input(self, folder: str, schedule_file: str = "") -> None:
        """前の段階の出力を受け取る。既定では何もしない。"""

    def on_back(self) -> None:
        """BACK_LABEL のボタンが押されたとき。"""

    def busy_keep(self) -> list[QWidget]:
        """処理中も止めない部品（中止ボタンなど）。"""
        return []

    def has_unsaved(self) -> bool:
        """書き出していない入力があるか（終了時の確認に使う）。"""
        return False

    def unsaved_message(self) -> str:
        """has_unsaved() のときに終了の確認で出す文。"""
        return "書き出していない入力があります。"

    def shutdown(self) -> None:
        """アプリの終了時に呼ぶ。動いている描画などを止める。"""

    # --- 共通の振る舞い ---
    def refresh(self) -> None:
        """入力が変わったら呼ぶ。実行ボタンの有効・無効を更新する。"""
        busy = self.runner is not None and self.runner.busy
        self.run_button.setEnabled(not busy and self.can_run())

    def set_busy(self, busy: bool) -> None:
        """この画面の処理の始まりと終わり。処理中は本文の入力部品を止める（終われば元に戻す）。"""
        self._busy = busy
        self.progress.setVisible(busy)
        if busy:
            self.progress.setRange(0, 0)   # 件数が分かるまでは動く表示
            self.clear_messages()
            keep = set(self.busy_keep())   # 部品そのものを持っておく（id だけだと、消えた部品の番号が使い回される）
            self._locked_inputs = [w for w in self._inner.findChildren(QWidget)
                                   if (isinstance(w, INPUT_TYPES) or w.property("busyLock"))
                                   and w.isEnabled() and w not in keep]
            for w in self._locked_inputs:
                w.setEnabled(False)
            self.back_button.setEnabled(False)
        else:
            for w in self._locked_inputs:
                w.setEnabled(True)
            self._locked_inputs = []
            self.back_button.setEnabled(True)
        self.refresh()

    def is_busy(self) -> bool:
        """この画面の処理の途中か。"""
        return self._busy

    def start_job(self, job: Job, on_done) -> bool:
        """処理を別スレッドで始める。終わったら on_done(戻り値) を呼ぶ。失敗は画面に出す。"""
        if self.runner is None:
            raise RuntimeError("runner が設定されていません")

        def done(result):
            self.set_busy(False)
            on_done(result)

        def failed(message: str):
            self.set_busy(False)
            self.show_error(message)

        self.set_busy(True)
        started = self.runner.start(job, done, failed, self.set_progress)
        if not started:
            self.set_busy(False)
            self.show_error("ほかの処理が終わるまでお待ちください。")
        return started

    def set_progress(self, done: int, total: int) -> None:
        self.progress.setRange(0, max(total, 1))
        self.progress.setValue(done)

    def clear_messages(self) -> None:
        self.error.hide()
        self.copy_button.hide()
        self.result_panel.hide()
        self.bottom_area.hide()
        self._set_run_quiet(False)

    def show_error(self, message: str) -> None:
        self.error.setText(message)
        self.error.show()
        self.copy_button.setText(error_details.COPY_LABEL)
        self._details = error_details.details_for(message)
        self.copy_button.setVisible(bool(self._details))
        self.bottom_area.show()

    def show_result(self, message: str, output_dir: str | Path | None = None,
                    forward_folder: str | Path | None = None, forward_extra: str | Path | None = None) -> None:
        """結果欄を出す。forward_* を省くと、出力フォルダをそのまま次の段階へ渡す。"""
        self._last_output = str(output_dir) if output_dir else ""
        self._forward_folder = str(forward_folder) if forward_folder else self._last_output
        self._forward_extra = str(forward_extra) if forward_extra else ""
        self.result_label.setText(message)
        self.open_button.setVisible(bool(self._last_output))
        self.next_button.setVisible(bool(self.NEXT_LABEL and self._last_output))
        self.result_panel.show()
        self.bottom_area.show()
        has_next = self.next_button.isVisibleTo(self.result_panel)
        self._set_run_quiet(has_next)
        if has_next:
            self.next_button.setFocus()
        self.status_message.emit(message)

    def _set_run_quiet(self, quiet: bool) -> None:
        """実行ボタンを通常の見た目に下げる（quiet=True）か、緑に戻す。押せるかどうかは変えない。"""
        if bool(self.run_button.property("quiet")) == quiet:
            return
        self.run_button.setProperty("quiet", quiet)
        st = self.run_button.style()
        st.unpolish(self.run_button)
        st.polish(self.run_button)

    def last_output(self) -> str:
        return self._last_output

    def _on_run_clicked(self) -> None:
        if self.can_run():
            self.clear_messages()
            self.run()

    def _open_output(self) -> None:
        if self._last_output and Path(self._last_output).is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._last_output))

    def _forward(self) -> None:
        if self._last_output:
            self.forward_requested.emit(self._forward_folder, self._forward_extra)
