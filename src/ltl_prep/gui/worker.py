"""時間のかかる処理を画面を止めずに実行する。

core/ の関数をそのまま別スレッドで呼び、結果を Qt のシグナルで画面へ戻す。
処理中の例外は画面に出してよい文面に直してから渡す。
"""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal

from ..ai.http import ProviderError
from . import error_details


def describe_error(exc: BaseException) -> str:
    """例外を画面に出す文面にする。

    文面を作るのは、こちらで中身を管理している例外（入力の誤り・ファイル操作・AI通信）だけ。
    ai/ の例外は送信側でキーを含めないようにしてある。
    それ以外は中身を出さず、種類だけを示す（想定外の文面に秘密情報が混じるのを避ける）。
    """
    if isinstance(exc, (ValueError, OSError, ProviderError)):
        msg = str(exc).strip()
        return msg or type(exc).__name__
    return error_details.unexpected_text(exc)


class _Signals(QObject):
    finished = pyqtSignal(object)   # 処理の戻り値
    failed = pyqtSignal(str)        # 画面に出す文面
    progress = pyqtSignal(int, int)  # 済み件数, 全件数


class Job(QRunnable):
    """fn(*args, **kwargs) を別スレッドで実行する。

    fn が progress 引数を受け取る場合は、report_progress を渡して進み具合を知らせられる。
    """

    def __init__(self, fn: Callable[..., Any], *args, with_progress: bool = False, **kwargs):
        super().__init__()
        self.setAutoDelete(False)   # 終わるまで Python 側で参照を持つ
        self.fn, self.args, self.kwargs = fn, args, kwargs
        self.signals = _Signals()
        if with_progress:
            self.kwargs["progress"] = self.signals.progress.emit

    def run(self) -> None:
        try:
            result = self.fn(*self.args, **self.kwargs)
        except Exception as exc:  # noqa: BLE001 — 画面に返すため全て受ける
            self.signals.failed.emit(describe_error(exc))
        else:
            self.signals.finished.emit(result)


class JobRunner(QObject):
    """Job を起動し、終わるまで参照を保持する。同時に1件だけ動かす。"""

    busy_changed = pyqtSignal(bool)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._current: Job | None = None

    @property
    def busy(self) -> bool:
        return self._current is not None

    def start(self, job: Job,
              on_done: Callable[[Any], None],
              on_error: Callable[[str], None],
              on_progress: Callable[[int, int], None] | None = None) -> bool:
        if self._current is not None:
            return False
        self._current = job
        job.signals.finished.connect(on_done)
        job.signals.failed.connect(on_error)
        if on_progress is not None:
            job.signals.progress.connect(on_progress)
        job.signals.finished.connect(self._clear)
        job.signals.failed.connect(self._clear)
        self.busy_changed.emit(True)
        self._pool.start(job)
        return True

    def _clear(self, *_):
        self._current = None
        self.busy_changed.emit(False)

    def wait(self, msecs: int = -1) -> bool:
        return self._pool.waitForDone(msecs)
