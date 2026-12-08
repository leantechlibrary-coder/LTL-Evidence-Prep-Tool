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

# 証拠説明書の画面で、PDFプレビューが占める幅の割合（%）。既定は広め（PDFを大きく見せる）
PREVIEW_SHARE_DEFAULT = 45
PREVIEW_SHARE_MIN, PREVIEW_SHARE_MAX = 20, 80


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
