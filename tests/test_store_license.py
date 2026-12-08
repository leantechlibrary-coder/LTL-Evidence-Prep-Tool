"""Store の試用の状態の判定（store_license）。本物の Store は Windows でだけ、呼べることを確かめる。"""

import datetime as dt
import sys
import threading

import pytest

from ltl_prep.store_license import LicenseState, StoreLicense, classify, message_for


def test_classify():
    day = dt.timedelta(days=1)
    assert classify(True, False, None) == LicenseState("full")
    assert classify(False, True, dt.timedelta(0)) == LicenseState("expired")
    assert classify(False, False, None) == LicenseState("expired")
    assert classify(True, True, 30 * day) == LicenseState("trial", 30)
    assert classify(True, True, 29 * day + dt.timedelta(hours=1)) == LicenseState("trial", 30)
    assert classify(True, True, dt.timedelta(hours=3)) == LicenseState("trial", 1)
    assert classify(True, True, dt.timedelta(0)) == LicenseState("trial", 1)
    assert classify(True, True, None) == LicenseState("trial", 1)


def test_usable_and_messages():
    assert LicenseState("unknown").usable and LicenseState("full").usable
    assert LicenseState("trial", 3).usable and not LicenseState("expired").usable
    assert message_for(LicenseState("trial", 3)) == "試用版：残り 3 日"
    assert message_for(LicenseState("expired")) == "試用期間が終わりました"
    assert message_for(LicenseState("full")) == message_for(LicenseState("unknown")) == ""


# --- 偽の Store（Windows.Services.Store の形をまねる） ---

class _Op:
    def __init__(self, result=None, error=None):
        self._result, self._error = result, error

    def get_results(self):
        if self._error:
            raise self._error
        return self._result

    @property
    def completed(self):
        return None

    @completed.setter
    def completed(self, handler):   # 本物も、完了済みなら設定したときにすぐ呼ぶ
        handler(self, 1)


class _License:
    def __init__(self, active, trial, remaining):
        self.is_active, self.is_trial, self.trial_time_remaining = active, trial, remaining


class _Ctx:
    def __init__(self, lic=None, purchase_status=0, fail=False):
        self.lic, self.purchase_status, self.fail = lic, purchase_status, fail
        self.purchase_ids = []

    def get_app_license_async(self):
        if self.fail:
            raise OSError("store unavailable")
        return _Op(self.lic)

    def request_purchase_async(self, store_id):
        self.purchase_ids.append(store_id)
        return _Op(type("R", (), {"status": self.purchase_status})())

    def add_offline_licenses_changed(self, handler):
        self.changed = handler
        return 1


def _store(ctx, hwnds=None):
    hwnds = hwnds if hwnds is not None else []

    class _SC:
        @staticmethod
        def get_default():
            return ctx
    return StoreLicense(loader=lambda: (_SC, lambda obj, hwnd: hwnds.append((obj, hwnd))))


def _read(store):
    got = []
    store.read(got.append)
    return got


def test_read_trial_and_full():
    assert _read(_store(_Ctx(_License(True, True, dt.timedelta(days=12))))) == [LicenseState("trial", 12)]
    assert _read(_store(_Ctx(_License(True, False, dt.timedelta(0))))) == [LicenseState("full")]
    assert _read(_store(_Ctx(_License(False, True, dt.timedelta(0))))) == [LicenseState("expired")]


def test_read_fails_open():
    """読めないときは unknown（使える扱い）。"""
    assert _read(StoreLicense(loader=lambda: None)) == [LicenseState("unknown")]
    assert _read(_store(_Ctx(fail=True))) == [LicenseState("unknown")]

    class _Bad(_Ctx):
        def get_app_license_async(self):
            return _Op(error=OSError("boom"))
    assert _read(_store(_Bad())) == [LicenseState("unknown")]


@pytest.mark.parametrize("status, expected", [(0, "purchased"), (1, "purchased"),
                                              (2, "not_purchased"), (3, "error"), (4, "error")])
def test_purchase_passes_window_and_store_id(status, expected):
    ctx, hwnds, got = _Ctx(purchase_status=status), [], []
    _store(ctx, hwnds).purchase(1234, got.append)
    assert got == [expected]
    assert hwnds == [(ctx, 1234)] and ctx.purchase_ids == ["9PM38HPWFNGJ"]


def test_purchase_without_store_is_error():
    got = []
    StoreLicense(loader=lambda: None).purchase(1, got.append)
    assert got == ["error"]


def test_watch_registers_once():
    ctx, calls = _Ctx(_License(True, False, None)), []
    s = _store(ctx)
    s.watch(lambda: calls.append(1))
    s.watch(lambda: calls.append(2))
    ctx.changed(None, None)
    assert calls == [1]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows の Store の部品を呼べることの確認")
def test_real_store_call_does_not_crash():
    """Windows では本物の部品を読み込めて、呼んでも落ちない（開発環境は Store から入れていないので、
    結果は製品版か不明になる）。"""
    s = StoreLicense()
    assert s.available
    got, ev = [], threading.Event()
    s.read(lambda st: (got.append(st), ev.set()))
    assert ev.wait(20)
    assert got[0].kind in ("full", "unknown")
