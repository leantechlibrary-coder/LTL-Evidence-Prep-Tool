"""想定外のエラーの「詳細をコピー」。不具合を知らせてもらうときに、原因の場所が分かるようにする。

入れるのは、アプリの版・エラーの種類・コードの中の場所（部品の名前・行・関数名）だけ。
例外の文面・ファイル名・パス・変数の中身は、証拠の内容やキーが混じるおそれがあるので入れない。
押したときにクリップボードへ入れるだけで、保存も送信もしない。
"""
from __future__ import annotations

from PyQt6.QtWidgets import QAbstractButton, QApplication

from .. import __version__

COPY_LABEL = "詳細をコピー"
COPY_TIP = "アプリの版・エラーの種類・コードの中の場所だけをコピーします。ファイル名や証拠の内容は入りません。"
COPIED_LABEL = "コピーしました"
MAX_FRAMES = 15   # 載せる場所の数（エラーが起きた所に近いものから）

_details: dict[str, str] = {}   # 画面に出した文面 → 詳細（同じ文面は新しいもので置き換える）


def unexpected_text(exc: BaseException) -> str:
    """想定外の例外の、画面に出す文面。詳細は details_for で取り出せるように覚えておく。"""
    text = f"予期しないエラーが発生しました（{type(exc).__name__}）"
    _details[text] = describe(exc)
    return text


def details_for(message: str) -> str:
    """画面に出した文面に当たる詳細。想定外のエラーでなければ空。"""
    return next((d for text, d in _details.items() if text in message), "")


def describe(exc: BaseException) -> str:
    """コピーする文面。"""
    places = []
    tb = exc.__traceback__
    while tb is not None:
        code = tb.tb_frame.f_code
        # ファイルのパスには利用者の名前が入り得るので、部品の名前（ltl_prep.core.split など）で書く
        places.append(f"  {tb.tb_frame.f_globals.get('__name__', '?')}:{tb.tb_lineno} {code.co_name}")
        tb = tb.tb_next
    return "\n".join([f"LTL 書証準備ツール {__version__}", f"エラーの種類：{type(exc).__name__}",
                      "場所（下ほど、エラーが起きた所に近い）：", *places[-MAX_FRAMES:]])


def copy(message: str, button: QAbstractButton) -> None:
    """詳細をクリップボードに入れ、ボタンの文字で知らせる。"""
    QApplication.clipboard().setText(details_for(message))
    button.setText(COPIED_LABEL)
