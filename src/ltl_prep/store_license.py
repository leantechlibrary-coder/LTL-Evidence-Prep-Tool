"""Microsoft Store の試用（30日）と購入の状態を読む。

Store の出品で「期限付きの無料試用」を設定している。試用が切れたあとにアプリを起動すると、
Windows が起動を止めて購入の画面を出す（Microsoft の説明）。それに頼り切らず、アプリでも
状態を読んで、残り日数の表示・使っている途中で切れたときの案内・購入ボタンを出す。

方針:
- 読めないとき（Windows 以外、Store から入れていない、Store の部品がない、呼び出しの失敗）は
  「unknown」とし、アプリは使える扱いにする。買った人を締め出さないことを優先する。
- Store から入れていないもの（開発中・手で入れた MSIX）は、Store が「製品版」と返す。
- 呼び出しは非同期（IAsyncOperation）にして、完了を Qt の側で受け取る。画面を止めない。
- 通信は Windows（Store のサービス）が行う。アプリは HTTP を使わない。

GUI からは独立させ、判定（classify）を pytest で確かめる。
"""

from __future__ import annotations

import datetime as _dt
import math
import sys
from dataclasses import dataclass
from typing import Callable, Literal

# Store の出品 ID（旧「証拠番号付与ツール」の出品を引き継いでいる）
STORE_ID = "9PM38HPWFNGJ"
STORE_PAGE_URL = f"ms-windows-store://pdp/?ProductId={STORE_ID}"

Kind = Literal["full", "trial", "expired", "unknown"]


@dataclass(frozen=True)
class LicenseState:
    kind: Kind
    days_left: int | None = None   # 試用中だけ。残りが1日未満でも 1 と数える（0 日と出さない）

    @property
    def usable(self) -> bool:
        return self.kind != "expired"


def classify(is_active: bool, is_trial: bool,
             remaining: _dt.timedelta | None) -> LicenseState:
    """StoreAppLicense の値から状態を決める。"""
    if not is_active:
        # 試用が切れた（または購入の記録が無効になった）
        return LicenseState("expired")
    if not is_trial:
        return LicenseState("full")
    if remaining is None or remaining.total_seconds() <= 0:
        # 試用中なのに残りがない＝期限ちょうど。次の確認で expired になる。使える扱いにする
        return LicenseState("trial", 1)
    return LicenseState("trial", max(1, math.ceil(remaining.total_seconds() / 86400)))


def message_for(state: LicenseState) -> str:
    """状態表示の文言（ステータスバー用）。製品版・不明は空。"""
    if state.kind == "trial":
        return f"試用版：残り {state.days_left} 日"
    if state.kind == "expired":
        return "試用期間が終わりました"
    return ""


def _store():
    """Store の部品を読み込む。Windows 以外・部品がないときは None。"""
    if sys.platform != "win32":
        return None
    try:
        from winrt.windows.services.store import StoreContext  # noqa: PLC0415
        from winrt.runtime.interop import initialize_with_window  # noqa: PLC0415
    except Exception:  # noqa: BLE001  部品がない・読み込めないときは試用の扱いをしない
        return None
    return StoreContext, initialize_with_window


class StoreLicense:
    """Store の呼び出しをまとめる。結果はコールバックで返す（Store の作業用スレッドから呼ばれる）。

    Qt から使うときは、コールバックの中でシグナルを emit して画面のスレッドに渡す。
    """

    def __init__(self, loader: Callable[[], object] = _store):
        self._mod = loader()
        self._ctx = None
        self._pending: dict[str, object] = {}   # 実行中の非同期操作（途中で回収されないよう持っておく）
        self._token = None

    @property
    def available(self) -> bool:
        return self._mod is not None

    def _context(self):
        if self._ctx is None and self._mod is not None:
            store_context, _ = self._mod
            self._ctx = store_context.get_default()
        return self._ctx

    def read(self, done: Callable[[LicenseState], None]) -> None:
        """状態を読む。読めないときは unknown を返す。"""
        try:
            ctx = self._context()
            if ctx is None:
                done(LicenseState("unknown"))
                return
            op = ctx.get_app_license_async()
        except Exception:  # noqa: BLE001
            done(LicenseState("unknown"))
            return

        def _completed(op_, _status):
            try:
                lic = op_.get_results()
                remaining = lic.trial_time_remaining if lic.is_trial else None
                state = classify(lic.is_active, lic.is_trial, remaining)
            except Exception:  # noqa: BLE001
                state = LicenseState("unknown")
            self._pending.pop("read", None)
            done(state)

        self._pending["read"] = op
        op.completed = _completed

    def watch(self, changed: Callable[[], None]) -> None:
        """使っている途中で状態が変わったとき（購入した・試用が切れた）に知らせてもらう。"""
        try:
            ctx = self._context()
            if ctx is not None and self._token is None:
                self._token = ctx.add_offline_licenses_changed(lambda _s, _a: changed())
        except Exception:  # noqa: BLE001
            pass

    def purchase(self, hwnd: int, done: Callable[[str], None]) -> None:
        """購入の画面を出す。結果は "purchased"・"not_purchased"・"error"。

        デスクトップアプリでは、画面の親ウィンドウ（hwnd）を先に渡す必要がある（IInitializeWithWindow）。
        """
        try:
            ctx = self._context()
            if ctx is None:
                done("error")
                return
            _, initialize_with_window = self._mod
            initialize_with_window(ctx, hwnd)
            op = ctx.request_purchase_async(STORE_ID)
        except Exception:  # noqa: BLE001
            done("error")
            return

        def _completed(op_, _status):
            try:
                status = int(op_.get_results().status)
                # StorePurchaseStatus: 0 Succeeded, 1 AlreadyPurchased, 2 NotPurchased,
                #                      3 NetworkError, 4 ServerError
                result = "purchased" if status in (0, 1) else ("not_purchased" if status == 2 else "error")
            except Exception:  # noqa: BLE001
                result = "error"
            self._pending.pop("purchase", None)
            done(result)

        self._pending["purchase"] = op
        op.completed = _completed
