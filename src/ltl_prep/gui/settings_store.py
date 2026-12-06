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


class AppSettings:
    def __init__(self, qsettings: QSettings | None = None):
        self.q = qsettings if qsettings is not None else QSettings(ORG, APP)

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
