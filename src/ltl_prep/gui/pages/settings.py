"""設定の画面：証拠説明書の「PDF読取」の読み取り方（OCR／AI）と、AIの送り先・モデル・APIキー。

- 読み取り方の既定は「OCRで読み取る」（このPCの中だけ・通信しない）。AIの設定は「AIで読み取る」のときだけ出す。

- APIキーは Windows 資格情報マネージャーにだけ保存する（credentials.KeyStore）。保存したキーは画面に出さない。
- Bedrock は短期キーだけ。保存せず、アプリを閉じると消える。期限とリージョンを表示する。
- Ollama・LM Studio はこのPC内で完結する（127.0.0.1 の決まったポートだけ）。モデルの一覧は
  「このPCのモデルを調べる」を押したときだけ取りに行く（起動時に通信しない）。
- LM Studio は「ネットワークに公開」（Serve on Local Network）をオフのまま使うよう案内する。
"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QVBoxLayout,
)

from ...ai import endpoints, providers
from ...ai.bedrock_key import BedrockKeyError, parse_short_term_key
from ...credentials import STORABLE
from ..settings_store import READ_AI, READ_OCR
from .schedule import LOCAL_READ_NOTE
from ..widgets import NoteBox, error_label, sub_label
from ..worker import Job
from .base import Page

# 移行元（証拠説明書作成支援ツール）の設定ファイル。APIキーが入っていることがある。
OLD_CONFIG = Path.home() / ".evidence_schedule_config.json"


def describe_destination(provider: str) -> str:
    text = _describe_destination(provider)
    if providers.is_local(provider) and endpoints.is_remote_session():
        text += "\n" + endpoints.REMOTE_SESSION_WARNING
    return text


def _describe_destination(provider: str) -> str:
    if provider == providers.OLLAMA:
        return ("このPCの中の Ollama で読み取ります。証拠の画像はPCの外に出ません。"
                "精度と速度は、モデルとPCの性能によります。")
    if provider == providers.LMSTUDIO:
        return ("このPCの中の LM Studio で読み取ります。証拠の画像はPCの外に出ません。\n"
                "LM Studio の Developer 画面でローカルサーバーを起動してください（ポートは既定の1234）。\n"
                "「Serve on Local Network」（ネットワークに公開）はオフのままにしてください。オンにすると、"
                "同じネットワークのほかの機器からこのPCのモデルを使えるようになります（既定はオフ）。\n"
                "「Require Authentication」もオフのまま使います（このアプリはキーを送りません）。")
    name = providers.DISPLAY_NAMES[provider]
    return f"各PDFの1ページ目の画像を {name} に送って読み取ります。送る前に、送るファイルの一覧を確認できます。"


def describe_remaining(expires_at: _dt.datetime, now: _dt.datetime | None = None) -> str:
    now = now or _dt.datetime.now(_dt.timezone.utc)
    mins = int((expires_at - now).total_seconds() // 60)
    local = expires_at.astimezone().strftime("%Y/%m/%d %H:%M")
    return f"{local} まで（あと{mins // 60}時間{mins % 60}分）"


class SettingsPage(Page):
    TITLE = "設定"
    LEAD = "証拠説明書の「PDF読取」の読み取り方と、AIで読み取るときの送り先・モデル・APIキーを設定します。"

    changed = pyqtSignal()   # 読み取り方・送り先・モデル・キーが変わった

    def build_body(self) -> None:
        self.settings = self.context["settings"]
        self.keys = self.context["keys"]

        if OLD_CONFIG.exists():
            self.body.addWidget(NoteBox(
                "以前の「証拠説明書作成支援ツール」の設定ファイルが残っています：\n"
                f"{OLD_CONFIG}\n"
                "APIキーが含まれていることがあります。このアプリでは使わないので、不要なら削除してください。"))

        self.body.addWidget(self._build_mode_box())
        self.ai_box = self._build_ai_box()
        self.body.addWidget(self.ai_box)
        self.body.addWidget(self._build_form_box())

        self.settings_error = error_label()
        self.settings_error.hide()
        self.body.addWidget(self.settings_error)

        self.mode_combo.setCurrentIndex(max(self.mode_combo.findData(self.settings.read_mode), 0))
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self._show_mode()

        idx = self.provider_combo.findData(self.settings.provider)
        self.provider_combo.setCurrentIndex(max(idx, 0))
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        self._show_provider()

    def _build_mode_box(self) -> QFrame:
        mode_box = QFrame()
        mode_box.setObjectName("panel")
        mg = QGridLayout(mode_box)
        mg.setContentsMargins(14, 12, 14, 12)
        mg.setHorizontalSpacing(12)
        mg.addWidget(QLabel("PDF読取"), 0, 0)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("OCRで読み取る（このPCの中だけ）", READ_OCR)
        self.mode_combo.addItem("AIで読み取る", READ_AI)
        mg.addWidget(self.mode_combo, 0, 1, Qt.AlignmentFlag.AlignLeft)
        self.mode_note = sub_label()
        mg.addWidget(self.mode_note, 1, 1)
        mg.setColumnStretch(1, 1)
        return mode_box

    def _build_ai_box(self) -> QFrame:
        box = QFrame()
        box.setObjectName("panel")
        g = QGridLayout(box)
        g.setContentsMargins(14, 12, 14, 12)
        g.setHorizontalSpacing(12)
        g.setVerticalSpacing(10)

        g.addWidget(QLabel("送り先"), 0, 0)
        self.provider_combo = QComboBox()
        for p in providers.PROVIDERS:
            self.provider_combo.addItem(providers.DISPLAY_NAMES[p], p)
        g.addWidget(self.provider_combo, 0, 1, Qt.AlignmentFlag.AlignLeft)
        self.dest_label = sub_label()
        g.addWidget(self.dest_label, 1, 1)

        g.addWidget(QLabel("モデル"), 2, 0)
        model_row = QHBoxLayout()
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setMinimumWidth(320)
        self.model_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        model_row.addWidget(self.model_combo)
        self.model_save = QPushButton("モデルを保存")
        self.model_save.clicked.connect(self._save_model)
        model_row.addWidget(self.model_save)
        self.ollama_search = QPushButton("このPCのモデルを調べる")
        self.ollama_search.clicked.connect(self._search_ollama)
        model_row.addWidget(self.ollama_search)
        model_row.addStretch(1)
        g.addLayout(model_row, 2, 1)
        self.model_note = sub_label()
        g.addWidget(self.model_note, 3, 1)

        self.key_label = QLabel("APIキー")
        g.addWidget(self.key_label, 4, 0, Qt.AlignmentFlag.AlignTop)
        g.addLayout(self._build_key_rows(), 4, 1)
        self.ocr_text_cloud = QCheckBox("このPCで読み取った文字も、クラウドのAIに添える")
        self.ocr_text_cloud.setToolTip("オンにすると、画像と一緒に1ページ目の文字（最大2,000文字）も送ります。"
                                       "このPCの中のAI（LM Studio・Ollama）には、いつも添えます。")
        self.ocr_text_cloud.setChecked(self.settings.ocr_text_to_cloud)
        self.ocr_text_cloud.toggled.connect(self._on_ocr_text_cloud)
        g.addWidget(self.ocr_text_cloud, 5, 1)
        g.setColumnStretch(1, 1)
        return box

    def _build_key_rows(self) -> QVBoxLayout:
        key_box = QVBoxLayout()
        self.key_status = QLabel()
        self.key_status.setTextFormat(Qt.TextFormat.PlainText)
        self.key_status.setWordWrap(True)
        key_box.addWidget(self.key_status)
        key_row = QHBoxLayout()
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setMinimumWidth(320)
        self.key_edit.setAccessibleName("APIキー")
        key_row.addWidget(self.key_edit, 1)
        self.key_show = QCheckBox("表示")
        self.key_show.toggled.connect(lambda on: self.key_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        key_row.addWidget(self.key_show)
        key_box.addLayout(key_row)
        opt_row = QHBoxLayout()
        self.remember = QCheckBox("このPCに保存する（Windows 資格情報マネージャー）")
        self.remember.setChecked(True)
        opt_row.addWidget(self.remember)
        opt_row.addStretch(1)
        self.key_save = QPushButton("キーを設定")
        self.key_save.clicked.connect(self._save_key)
        self.key_delete = QPushButton("キーを削除")
        self.key_delete.clicked.connect(self._delete_key)
        opt_row.addWidget(self.key_save)
        opt_row.addWidget(self.key_delete)
        key_box.addLayout(opt_row)
        self.key_note = sub_label()
        key_box.addWidget(self.key_note)
        return key_box

    def _build_form_box(self) -> QFrame:
        form_box = QFrame()
        form_box.setObjectName("panel")
        fl = QVBoxLayout(form_box)
        fl.setContentsMargins(14, 12, 14, 12)
        fl.addWidget(QLabel("証拠説明書の書き方"))
        self.paper_remark = QCheckBox("紙をスキャンしたPDFの備考に「紙を電子化」と入れる")
        self.paper_remark.setToolTip("最高裁の記載例どおり。もともとデータの書類（電子契約・システムが出した請求書など）"
                                     "には入れず、備考を黄色にして知らせます。")
        self.paper_remark.setChecked(self.settings.paper_remark)
        self.paper_remark.toggled.connect(lambda on: setattr(self.settings, "paper_remark", on))
        fl.addWidget(self.paper_remark)
        self.old_style = QCheckBox("旧法の書式で書き出す（2026年5月20日以前に提起した事件）")
        self.old_style.setToolTip("「原本・写しの別」の列を書き、電磁的記録の注記を入れません。")
        self.old_style.setChecked(self.settings.old_style)
        self.old_style.toggled.connect(lambda on: setattr(self.settings, "old_style", on))
        fl.addWidget(self.old_style)
        fl.addWidget(sub_label("新法の書式（既定）では、表の「原本・写し」が空の行は電磁的記録として出す扱いになります。"
                               "紙の原本を出すときなどだけ「原本」「写し」を選んでください。"))
        return form_box

    def showEvent(self, e):  # noqa: N802 — 開くたびにキーの状態を出し直す（期限の残り時間など）
        self._show_key_status()
        super().showEvent(e)

    def _on_ocr_text_cloud(self, on: bool) -> None:
        self.settings.ocr_text_to_cloud = on
        self.changed.emit()

    # --- 表示 ---
    def read_mode(self) -> str:
        return self.mode_combo.currentData()

    def _on_mode_changed(self, _i: int) -> None:
        self.settings.read_mode = self.read_mode()
        self._show_mode()
        self.changed.emit()

    def _show_mode(self) -> None:
        ai = self.read_mode() == READ_AI
        self.ai_box.setVisible(ai)
        if ai:
            self.mode_note.setText("各PDFの1ページ目をAIで読み取ります。送り先・モデル・APIキーは下で設定します。")
        else:
            self.mode_note.setText("各PDFの1ページ目を、このPCの中で読み取って下書きを作ります。"
                                   "通信はしません。確かでない欄は黄色になります。\n"
                                   + LOCAL_READ_NOTE)

    def provider(self) -> str:
        return self.provider_combo.currentData()

    def _on_provider_changed(self, _i: int) -> None:
        self.settings.provider = self.provider()
        self.key_edit.clear()
        self._show_provider()
        self.changed.emit()

    def _show_provider(self) -> None:
        p = self.provider()
        self.settings_error.hide()
        self.dest_label.setText(describe_destination(p))

        self.model_combo.clear()
        current = self.settings.model(p)
        default = providers.DEFAULT_MODELS.get(p, "")
        for m in [default, current]:
            if m and self.model_combo.findText(m) < 0:
                self.model_combo.addItem(m)
        self.model_combo.setCurrentText(current)
        is_local = providers.is_local(p)
        self.ollama_search.setVisible(is_local)
        self.ocr_text_cloud.setVisible(not is_local)
        if is_local:
            self.model_note.setText("Gemma 系・Qwen 系の画像対応モデルだけ使えます。「このPCのモデルを調べる」で一覧を出せます。"
                "画像を読むには、モデルの画像用の部品（mmproj）も入っている必要があります。")
        else:
            self.model_note.setText(f"既定は {default}。一覧にないモデルは名前を入力して「モデルを保存」を押してください。")

        needs_key = not is_local
        for w in (self.key_label, self.key_status, self.key_edit, self.key_show,
                  self.remember, self.key_save, self.key_delete, self.key_note):
            w.setVisible(needs_key)
        can_store = self.keys.can_persist and p in STORABLE
        self.remember.setVisible(needs_key and p != providers.BEDROCK)
        self.remember.setEnabled(can_store)
        self.remember.setChecked(can_store)
        if p == providers.BEDROCK:
            self.key_edit.setPlaceholderText("bedrock-api-key- で始まる短期キーを貼り付け")
            self.key_note.setText("短期キー（最長12時間）だけ使えます。保存せず、アプリを閉じると消えます。")
        elif can_store:
            self.key_edit.setPlaceholderText("APIキーを貼り付け")
            self.key_note.setText("保存したキーは画面に表示しません。変えるときは新しいキーを貼り付けてください。")
        else:
            self.key_edit.setPlaceholderText("APIキーを貼り付け")
            self.key_note.setText("このPCでは資格情報マネージャーに保存できないため、アプリを閉じるとキーは消えます。")
        self._show_key_status()

    def _show_key_status(self) -> None:
        p = self.provider()
        key = self.keys.get(p)
        if providers.is_local(p):
            return
        if not key:
            self.key_status.setText("未設定")
            self.key_delete.setEnabled(False)
            return
        self.key_delete.setEnabled(True)
        if p == providers.BEDROCK:
            try:
                k = parse_short_term_key(key)
            except BedrockKeyError as exc:
                self.key_status.setText(f"設定済みのキーは使えません：{exc}")
                return
            text = f"設定済み（リージョン {k.region}、有効期限 {describe_remaining(k.expires_at)}）"
            problem = providers.bedrock_region_problem(self.settings.model(p), k.region)
            self.key_status.setText(text + ("\n" + problem if problem else ""))
            return
        self.key_status.setText("設定済み（このPCに保存）" if self.keys.is_saved(p) else "設定済み（アプリを閉じると消えます）")

    def _show_problem(self, text: str) -> None:
        self.settings_error.setText(text)
        self.settings_error.show()

    # --- 操作 ---
    def _save_model(self) -> None:
        try:
            self.settings.set_model(self.provider(), self.model_combo.currentText())
        except ValueError as exc:
            self._show_problem(str(exc))
            return
        self.settings_error.hide()
        self._show_key_status()   # モデル名の頭とキーのリージョンが合っているかを出し直す
        self.status_message.emit(f"モデルを {self.model_combo.currentText().strip()} にしました。")
        self.changed.emit()

    def _save_key(self) -> None:
        p = self.provider()
        key = self.key_edit.text().strip()
        if not key:
            return
        if p == providers.BEDROCK:
            try:
                parse_short_term_key(key)
            except BedrockKeyError as exc:
                self._show_problem(str(exc))
                return
        self.keys.set(p, key, remember=self.remember.isChecked() and self.remember.isEnabled())
        self.key_edit.clear()
        self.key_show.setChecked(False)
        self.settings_error.hide()
        self._show_key_status()
        self.changed.emit()

    def _delete_key(self) -> None:
        p = self.provider()
        self.keys.delete(p)
        self._show_key_status()
        self.changed.emit()

    def _search_ollama(self) -> None:
        p = self.provider()
        app = "Ollama" if p == providers.OLLAMA else "LM Studio"
        lister = providers.list_ollama_vision_models if p == providers.OLLAMA else providers.list_lmstudio_vision_models
        self.settings_error.hide()
        self.ollama_search.setEnabled(False)

        def done(models: list[str]):
            self.ollama_search.setEnabled(True)
            current = self.model_combo.currentText()
            self.model_combo.clear()
            self.model_combo.addItems(models)
            if current in models:
                self.model_combo.setCurrentText(current)
            if not models:
                example = "gemma3・qwen4" if p == providers.OLLAMA else "Gemma 4・Qwen4 など"
                self._show_problem(
                    f"使えるモデルが見つかりませんでした。{app} で Gemma 系・Qwen 系の画像対応モデル"
                    f"（例：{example}）を入れてから、もう一度調べてください。")
            else:
                self.status_message.emit(f"{len(models)}個のモデルが見つかりました。")

        def failed(_msg: str):
            self.ollama_search.setEnabled(True)
            what = "Ollama が起動しているか" if p == providers.OLLAMA else "LM Studio のローカルサーバーが起動しているか（ポート1234）"
            self._show_problem(f"このPCの {app} に接続できませんでした。{what}確かめてください。")

        if self.runner is None or not self.runner.start(Job(lister), done, failed):
            self.ollama_search.setEnabled(True)
            self._show_problem("ほかの処理が終わるまでお待ちください。")
