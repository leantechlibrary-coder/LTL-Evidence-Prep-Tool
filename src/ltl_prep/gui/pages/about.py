"""このソフトについて：版・著作権・動作環境・免責事項・操作説明書・README・ライセンス
（本体の AGPL v3 と第三者ライセンス一覧）。

免責事項は「証拠番号付与ツール」の About と同じ文に、AI・OCR の読み取りの誤りを加えたもの。
README と操作説明書は ltl_prep/guide/ の文書（README の {disclaimer}・{source_url} は表示時に埋める）。

AGPL v3 の求めに合わせ、ソースコードの公開場所を示す。リンク先はこの版のタグ（v<版>）にする。
Store に出す版には必ずタグを打つこと（CLAUDE.md）。
リンクは押したときに既定のブラウザで開くだけで、このアプリ自身は通信しない。
"""
from __future__ import annotations

from importlib import resources

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QTabWidget, QVBoxLayout,
)

from ... import __version__
from ..widgets import sub_label
from .base import Page

COPYRIGHT = "© 2026 Lean Tech Library"
REPO_URL = "https://github.com/leantechlibrary-coder/LTL-Evidence-Prep-Tool"

# 免責文の正本（この画面と README で同じ文を使う）
DISCLAIMER = (
    "本ソフトウェアは、明示・黙示を問わず、商品性、特定目的への"
    "適合性、正確性、継続的動作等のいかなる保証も行わず、"
    "現状有姿（AS IS）で提供されます。\n"
    "開発者は、本ソフトウェアの使用・使用不能に起因する"
    "直接的・間接的・付随的・特別・懲罰的損害（出力結果の誤り、"
    "OCR・AIによる読み取りや推定の誤り、ファイルの消失、業務上の損失等を含むがこれに限らない）について、"
    "一切の責任を負いません。\n"
    "出力結果の確認およびバックアップの取得は、"
    "利用者の責任において行ってください。\n"
    "動作保証・バグ修正・機能追加・質問対応等のサポートは"
    "提供しません。"
)

ABOUT_TEXT = (
    "【動作環境】\n"
    "Windows 10 / 11 (64bit)\n\n"
    "【重要】\n"
    "本ソフトウェアは法律専門職の業務効率化を目的としており、"
    "専門知識を前提とした設計です。\n\n"
    "【免責事項】\n"
    + DISCLAIMER + "\n\n"
    "【開発・販売】\n"
    "Lean Tech Library\n\n"
    "ご使用前に操作説明書・READMEをご確認ください。"
)


def source_url(version: str = __version__) -> str:
    """この版のソースコードの場所（タグ）。"""
    return f"{REPO_URL}/tree/v{version}"


def read_guide(name: str) -> str:
    """同梱の操作説明書・README を読む。README の差し込み欄を埋める。"""
    try:
        text = (resources.files("ltl_prep") / "guide" / name).read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return f"文書（{name}）が見つかりません。インストールが壊れている可能性があります。"
    return text.replace("{disclaimer}", DISCLAIMER).replace("{source_url}", source_url())


def read_license(name: str) -> str:
    """パッケージに同梱したライセンス文書を読む。見つからなければその旨の文を返す。"""
    try:
        return (resources.files("ltl_prep") / "licenses" / name).read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return f"ライセンス文書（{name}）が見つかりません。インストールが壊れている可能性があります。"


class AboutPage(Page):
    TITLE = "このソフトについて"
    BODY_EXPANDS = True

    def build_body(self) -> None:
        box = QFrame()
        box.setObjectName("panel")
        v = QVBoxLayout(box)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(6)
        name = QLabel(f"LTL 書証準備ツール　バージョン {__version__}")
        name.setObjectName("pageTitle")
        v.addWidget(name)
        v.addWidget(QLabel(COPYRIGHT))
        v.addWidget(sub_label(
            "このソフトはフリーソフトウェアです。GNU Affero General Public License v3 の条件のもとで、"
            "再配布・改変できます。このソフトは無保証です（ライセンス第15条・第16条）。"))
        v.addWidget(sub_label("この版のソースコードは次の場所で公開しています。"))
        # 配色の表にリンク色はないので、URLは文字で見せ、開くのはボタンにする（HTMLは使わない）
        row = QHBoxLayout()
        self.source_label = QLabel(source_url())
        self.source_label.setTextFormat(Qt.TextFormat.PlainText)
        self.source_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.source_button = QPushButton("ブラウザで開く")
        self.source_button.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(source_url())))
        row.addWidget(self.source_label)
        row.addWidget(self.source_button)
        row.addStretch(1)
        v.addLayout(row)
        self.body.addWidget(box)

        # 全文は開いたときに読む（起動を遅くしないため）。先頭は動作環境・免責事項
        self.tabs = QTabWidget()
        self._texts: dict[str, QPlainTextEdit] = {}
        self._readers = {}
        for label, key, reader, wrap in (
                ("動作環境・免責事項", "about", lambda _k: ABOUT_TEXT, True),
                ("操作説明書", "manual.txt", read_guide, False),
                ("README", "readme.txt", read_guide, False),
                ("このソフトのライセンス（AGPL v3）", "LICENSE.txt", read_license, False),
                ("第三者ライセンス一覧", "THIRDPARTY_LICENSES.txt", read_license, False)):
            view = QPlainTextEdit()
            view.setReadOnly(True)
            view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth if wrap
                                 else QPlainTextEdit.LineWrapMode.NoWrap)
            self._texts[key] = view
            self._readers[key] = reader
            self.tabs.addTab(view, label)
        self.body.addWidget(self.tabs, 1)
        self._loaded = False

    def showEvent(self, e):  # noqa: N802
        if not self._loaded:
            for key, view in self._texts.items():
                view.setPlainText(self._readers[key](key))
            self._loaded = True
        super().showEvent(e)
