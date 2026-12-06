"""APIキーの保管。

- 保存先は Windows 資格情報マネージャーだけ（keyring の Windows 用の仕組みを使う）。
- それが使えない環境では保存しない。起動中だけメモリに持ち、終了時に消える。
- 平文ファイルや自作の暗号化は使わない。
- Bedrock の短期キーは保存しない（12時間以内に切れるため）。Ollama はキーが要らない。
- キーの値をログや例外メッセージに出さない。
"""
from __future__ import annotations

SERVICE = "LTL-Evidence-Prep"
STORABLE = ("anthropic", "openai", "google")   # 保存してよいプロバイダ


def _vault():
    """Windows 資格情報マネージャーを指す keyring の仕組みを返す。使えなければ None。"""
    try:
        import keyring
        from keyring.backends import Windows  # Windows 以外では読み込めない
        backend = Windows.WinVaultKeyring()
        if backend.priority <= 0:
            return None
        keyring.set_keyring(backend)
        return keyring
    except Exception:  # noqa: BLE001 - 使えない理由を問わず「保存しない」に倒す
        return None


class KeyStore:
    """APIキーの出し入れ。vault を差し替えられるのはテストのため。"""

    def __init__(self, vault=None, use_os_vault: bool = True):
        self._vault = vault if vault is not None else (_vault() if use_os_vault else None)
        self._memory: dict[str, str] = {}

    @property
    def can_persist(self) -> bool:
        """キーを保存できる環境か（できなければ起動中だけ保持）。"""
        return self._vault is not None

    def get(self, provider: str) -> str:
        if provider in self._memory:
            return self._memory[provider]
        if self._vault is not None and provider in STORABLE:
            try:
                return self._vault.get_password(SERVICE, provider) or ""
            except Exception:  # noqa: BLE001
                return ""
        return ""

    def set(self, provider: str, key: str, remember: bool = True) -> bool:
        """キーを設定する。保存できた場合は True、起動中だけの保持なら False。"""
        key = (key or "").strip()
        self._memory[provider] = key
        if remember and self._vault is not None and provider in STORABLE and key:
            try:
                self._vault.set_password(SERVICE, provider, key)
                return True
            except Exception:  # noqa: BLE001
                return False
        return False

    def is_saved(self, provider: str) -> bool:
        """資格情報マネージャーに保存されているか（キーの値は返さない）。"""
        if self._vault is None or provider not in STORABLE:
            return False
        try:
            return bool(self._vault.get_password(SERVICE, provider))
        except Exception:  # noqa: BLE001
            return False

    def delete(self, provider: str) -> None:
        self._memory.pop(provider, None)
        if self._vault is not None and provider in STORABLE:
            try:
                self._vault.delete_password(SERVICE, provider)
            except Exception:  # noqa: BLE001 - もともと無い場合も含む
                pass

    def clear_memory(self) -> None:
        self._memory.clear()
