"""配色とスタイルシート。

色は docs/design.md §8 の表と一致させる。従来の4ツールの配色を引き継ぎ、
ツールごとに少しずつ違っていた値をここに統一した。
フォントは OS に入っているものだけを使う（外部からの取得はしない）。
"""

from __future__ import annotations

# --- 色（design.md §8） -------------------------------------------------
BG = "#F0F0F0"            # 背景
PANEL = "#FFFFFF"         # パネル・表
TEXT = "#222222"          # 本文
SUBTEXT = "#777777"       # 補足文字
BORDER = "#CCCCCC"        # 枠線
PRIMARY = "#2E7D32"       # 実行ボタン
PRIMARY_PRESSED = "#1B5E20"
PRIMARY_TEXT = "#FFFFFF"
SELECTED_ROW = "#E3F2FD"  # 選択行
NAV_SELECTED = "#2196F3"  # 選択中の項目（ナビ等）
NAV_SELECTED_TEXT = "#FFFFFF"
DETOUR_BG = "#E8F1FB"     # 証拠一覧の「分割する」「墨消しする」（ほかのボタンと見分ける薄い青）
DETOUR_BORDER = "#90CAF9"
DETOUR_HOVER = "#D2E6F8"
NOTE_BG = "#FFF9C4"       # 注意書き
NOTE_BORDER = "#FBC02D"
ERROR = "#C62828"         # エラー

# 無効状態は新しい色を増やさず、背景色＋補足文字色で表す
DISABLED_TEXT = SUBTEXT

# Windows 標準の日本語UIフォントを優先し、なければ Qt の既定に任せる
FONT_FAMILIES = ("Yu Gothic UI", "Meiryo UI", "Meiryo")
FONT_POINT_SIZE = 10


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def relative_luminance(color: str) -> float:
    """WCAG 2.x の相対輝度。"""
    def channel(v: int) -> float:
        s = v / 255
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(v) for v in _hex_to_rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(fg: str, bg: str) -> float:
    a, b = relative_luminance(fg), relative_luminance(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def stylesheet() -> str:
    """アプリ全体に適用する Qt スタイルシート。

    objectName / プロパティで役割を指定する:
      QPushButton#primary   実行ボタン・結果欄の「進む」ボタン（緑）
      QPushButton#primary[quiet="true"]  結果が出ている間の実行ボタン（通常の見た目）
      QPushButton[role="detour"]  証拠一覧から別の画面へ寄り道するボタン（薄い青）
      QLabel#pageTitle      画面の見出し
      QLabel[role="sub"]    補足文字
      QLabel[role="error"]  エラー文
      QFrame#note           注意書き（黄）
      QListWidget#nav       左のナビ
    """
    return f"""
QWidget {{
    color: {TEXT};
}}
QMainWindow, QWidget#pageArea {{
    background: {BG};
}}
QListWidget#nav {{
    background: {PANEL};
    border: none;
    border-right: 1px solid {BORDER};
    outline: 0;
    padding: 6px 0;
}}
QListWidget#nav::item {{
    padding: 10px 14px;
    margin: 1px 6px;
    border-radius: 4px;
}}
QListWidget#nav::item:hover:!selected {{
    background: {SELECTED_ROW};
}}
QListWidget#nav::item:selected {{
    background: {NAV_SELECTED};
    color: {NAV_SELECTED_TEXT};
}}
QLabel#pageTitle {{
    font-size: 15pt;
    font-weight: bold;
}}
QLabel[role="sub"] {{
    color: {SUBTEXT};
}}
QLabel[role="error"] {{
    color: {ERROR};
}}
QFrame#panel {{
    background: {PANEL};
    border: 1px solid {BORDER};
    border-radius: 4px;
}}
QLabel#preview {{
    background: {BG};
    border: 1px solid {BORDER};
    border-radius: 4px;
}}
QFrame#footer {{
    background: {PANEL};
    border: none;
    border-top: 1px solid {BORDER};
}}
QFrame#note {{
    background: {NOTE_BG};
    border: 1px solid {NOTE_BORDER};
    border-radius: 4px;
}}
QFrame#note QLabel {{
    background: transparent;
}}
QLineEdit, QPlainTextEdit, QTextEdit {{
    background: {PANEL};
    border: 1px solid {BORDER};
    border-radius: 3px;
    padding: 4px 6px;
    selection-background-color: {NAV_SELECTED};
    selection-color: {NAV_SELECTED_TEXT};
}}
/* QSpinBox・QComboBox はスタイルシートを当てると矢印ボタンの描画が崩れるため、Fusion の既定に任せる */
QLineEdit:read-only {{
    background: {BG};
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: 1px solid {NAV_SELECTED};
}}
QPushButton {{
    background: {PANEL};
    border: 1px solid {BORDER};
    border-radius: 4px;
    padding: 6px 14px;
}}
QPushButton:hover {{
    background: {SELECTED_ROW};
}}
QPushButton:disabled {{
    color: {DISABLED_TEXT};
    background: {BG};
}}
QPushButton[role="detour"] {{
    background: {DETOUR_BG};
    border: 1px solid {DETOUR_BORDER};
}}
QPushButton[role="detour"]:hover {{
    background: {DETOUR_HOVER};
}}
QPushButton[role="detour"]:disabled {{
    color: {DISABLED_TEXT};
    background: {BG};
    border: 1px solid {BORDER};
}}
QPushButton#primary {{
    background: {PRIMARY};
    color: {PRIMARY_TEXT};
    border: 1px solid {PRIMARY};
    font-weight: bold;
    padding: 8px 22px;
}}
QPushButton#primary:hover {{
    background: {PRIMARY};
    border: 1px solid {PRIMARY_PRESSED};
}}
QPushButton#primary:pressed {{
    background: {PRIMARY_PRESSED};
    border: 1px solid {PRIMARY_PRESSED};
}}
QPushButton#primary:disabled {{
    background: {BG};
    border: 1px solid {BORDER};
    color: {DISABLED_TEXT};
}}
/* 結果が出て「進む」ボタンが緑になっている間、実行ボタンは通常の見た目にする */
QPushButton#primary[quiet="true"] {{
    background: {PANEL};
    color: {TEXT};
    border: 1px solid {BORDER};
    font-weight: normal;
}}
QPushButton#primary[quiet="true"]:hover {{
    background: {SELECTED_ROW};
}}
QPushButton#primary[quiet="true"]:disabled {{
    background: {BG};
    color: {DISABLED_TEXT};
}}
QTableWidget, QTableView, QListWidget {{
    background: {PANEL};
    border: 1px solid {BORDER};
    gridline-color: {BORDER};
    selection-background-color: {SELECTED_ROW};
    selection-color: {TEXT};
}}
QHeaderView::section {{
    background: {BG};
    border: none;
    border-right: 1px solid {BORDER};
    border-bottom: 1px solid {BORDER};
    padding: 4px 6px;
}}
QProgressBar {{
    background: {PANEL};
    border: 1px solid {BORDER};
    border-radius: 3px;
    text-align: center;
    height: 16px;
}}
QProgressBar::chunk {{
    background: {PRIMARY};
}}
QStatusBar {{
    background: {PANEL};
    border-top: 1px solid {BORDER};
    color: {SUBTEXT};
}}
"""
