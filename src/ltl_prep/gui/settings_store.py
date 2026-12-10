"""アプリの設定（秘密でないものだけ）。

保存するのは「送り先の会社」と「会社ごとのモデル名」だけ。APIキーはここに置かない
（credentials.py が Windows 資格情報マネージャーにだけ保存する）。
保存先は Qt の QSettings（Windows ではレジストリの HKCU 配下）。
読み出した値は検証し、おかしければ既定値に戻す。
"""
from __future__ import annotations

from PyQt6.QtCore import QSettings

from ..ai import providers

ORG = "Lean Tech Library"
APP = "LTL-Evidence-Prep"

# 証拠説明書の「PDF読取」の読み取り方。既定はOCR（このPCの中だけ・通信しない）
READ_OCR, READ_AI = "ocr", "ai"
READ_MODES = (READ_OCR, READ_AI)

# 証拠説明書の画面で、PDFプレビューが占める幅の割合（%）。表（入力欄）を広めにとる（Opu 2026-12-10）
PREVIEW_SHARE_DEFAULT = 38
PREVIEW_SHARE_MIN, PREVIEW_SHARE_MAX = 20, 80
# 証拠説明書の表の文字の大きさ（pt）。拡大して入力しやすくする
TABLE_FONT_MIN, TABLE_FONT_MAX = 9, 24


class AppSettings:
    def __init__(self, qsettings: QSettings | None = None):
        self.q = qsettings if qsettings is not None else QSettings(ORG, APP)

    # --- 読み取り方 ---
    @property
    def read_mode(self) -> str:
        v = self.q.value("read/mode", READ_OCR)
        return v if v in READ_MODES else READ_OCR

    @read_mode.setter
    def read_mode(self, value: str) -> None:
        if value not in READ_MODES:
            raise ValueError(f"未対応の読み取り方です: {value}")
        self.q.setValue("read/mode", value)
        self.q.sync()

    # --- 証拠説明書の下書きの書き方 ---
    def _flag(self, key: str, default: bool) -> bool:
        v = self.q.value(key, default)
        if isinstance(v, str):
            return v.lower() in ("1", "true", "yes")
        return bool(v)

    @property
    def paper_remark(self) -> bool:
        """紙のスキャンと判定したPDFの備考に「紙を電子化」を入れる（既定オン。最高裁の記載例どおり）。"""
        return self._flag("schedule/paper_remark", True)

    @paper_remark.setter
    def paper_remark(self, value: bool) -> None:
        self.q.setValue("schedule/paper_remark", bool(value))
        self.q.sync()

    @property
    def old_style(self) -> bool:
        """旧法事件（2026年5月20日以前に提起）の書式：「原本・写しの別」の列を書き、電磁的記録の注記を入れない。"""
        return self._flag("schedule/old_style", False)

    @old_style.setter
    def old_style(self, value: bool) -> None:
        self.q.setValue("schedule/old_style", bool(value))
        self.q.sync()

    @property
    def ocr_text_to_cloud(self) -> bool:
        """AIで読み取るとき、PC内のOCRの文字をクラウドのAIにも添える（既定オフ。PC内のAIには常に添える）。"""
        return self._flag("ai/ocr_text_cloud", False)

    @ocr_text_to_cloud.setter
    def ocr_text_to_cloud(self, value: bool) -> None:
        self.q.setValue("ai/ocr_text_cloud", bool(value))
        self.q.sync()

    # --- 証拠説明書の画面のプレビューの幅 ---
    @property
    def preview_share(self) -> int:
        try:
            v = int(self.q.value("schedule/preview_share", PREVIEW_SHARE_DEFAULT))
        except (TypeError, ValueError):
            return PREVIEW_SHARE_DEFAULT
        return v if PREVIEW_SHARE_MIN <= v <= PREVIEW_SHARE_MAX else PREVIEW_SHARE_DEFAULT

    @preview_share.setter
    def preview_share(self, value: int) -> None:
        # 境界のドラッグ中に何度も呼ばれるので、ここではディスクへの書き出しを急がない（QSettings が後でまとめて書く）
        self.q.setValue("schedule/preview_share", max(PREVIEW_SHARE_MIN, min(int(value), PREVIEW_SHARE_MAX)))

    # --- 証拠説明書の表の文字の大きさ（pt）。0 は既定 ---
    @property
    def table_font_pt(self) -> int:
        try:
            v = int(self.q.value("schedule/table_font_pt", 0))
        except (TypeError, ValueError):
            return 0
        return v if TABLE_FONT_MIN <= v <= TABLE_FONT_MAX else 0

    @table_font_pt.setter
    def table_font_pt(self, value: int) -> None:
        self.q.setValue("schedule/table_font_pt", max(TABLE_FONT_MIN, min(int(value), TABLE_FONT_MAX)))

    # --- 送り先 ---
    @property
    def provider(self) -> str:
        v = self.q.value("ai/provider", providers.ANTHROPIC)
        return v if v in providers.PROVIDERS else providers.ANTHROPIC

    @provider.setter
    def provider(self, value: str) -> None:
        if value not in providers.PROVIDERS:
            raise ValueError(f"未対応の送り先です: {value}")
        self.q.setValue("ai/provider", value)
        self.q.sync()

    # --- モデル ---
    def model(self, provider: str) -> str:
        v = self.q.value(f"ai/model/{provider}", "")
        if isinstance(v, str) and v and providers.is_valid_model_name(provider, v):
            return v
        return providers.DEFAULT_MODELS.get(provider, "")

    def set_model(self, provider: str, model: str) -> None:
        model = (model or "").strip()
        if not providers.is_valid_model_name(provider, model):
            raise ValueError("モデル名に使えない文字が含まれています（英数字と . - _ : だけ）。")
        self.q.setValue(f"ai/model/{provider}", model)
        self.q.sync()
