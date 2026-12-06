"""このソフトについて：版・著作権・ライセンス（本体の AGPL v3 と第三者ライセンス一覧）。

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


def source_url(version: str = __version__) -> str:
    """この版のソースコードの場所（タグ）。"""
    return f"{REPO_URL}/tree/v{version}"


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

        # 全文は開いたときに読む（起動を遅くしないため）
        self.tabs = QTabWidget()
        self._texts: dict[str, QPlainTextEdit] = {}
        for label, filename in (("このソフトのライセンス（AGPL v3）", "LICENSE.txt"),
                                ("第三者ライセンス一覧", "THIRDPARTY_LICENSES.txt")):
            view = QPlainTextEdit()
            view.setReadOnly(True)
            view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            self._texts[filename] = view
            self.tabs.addTab(view, label)
        self.body.addWidget(self.tabs, 1)
        self._loaded = False

    def showEvent(self, e):  # noqa: N802
        if not self._loaded:
            for filename, view in self._texts.items():
                view.setPlainText(read_license(filename))
            self._loaded = True
        super().showEvent(e)
