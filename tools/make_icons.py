"""アプリのアイコン一式（packaging/assets/）を作る。

デザインは案C「分けて振る」（2026-12-06 に決定）：紙が3枚に分かれ、赤い番号 1・2・3 が付き、
緑のチェックで仕上がる。背景は水色。既存の番号付与ツールの絵（白い紙・赤い数字・水色）と仲間に見える。
色はアプリの配色表（docs/design.md §8）の色を使う。

32px 以下は細部が潰れるので、線を太くし番号と本文の線を省いた簡略版を描く。

使い方:  uv run --with pillow==13.0.0 python tools/make_icons.py <Noto Sans CJK JP Black のフォント> [フォント番号]
  例（Debian/Ubuntu）: uv run --with pillow==13.0.0 python tools/make_icons.py \\
                         /usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc 0
Pillow はこのスクリプトだけで使い、アプリの依存には入れない。
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[1] / "packaging" / "assets"

BG = "#E3F2FD"        # 選択行の色（水色）
PAPER = "#FFFFFF"
EDGE = "#90A4AE"      # 紙の縁
EDGE_SMALL = "#78909C"
LINE = "#CFD8DC"      # 本文の線
RED = "#C62828"       # エラー色（番号）
GREEN = "#2E7D32"     # 実行ボタンの色（チェック）
SCALE = 8             # 大きく描いて縮め、縁をなめらかにする
UNIT = 300            # デザインの座標系（300×300）


class Pen:
    def __init__(self, size: int, font_path: str, font_index: int):
        self.k = size * SCALE / UNIT
        self.img = Image.new("RGBA", (size * SCALE, size * SCALE), (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.img)
        self.font_path, self.font_index = font_path, font_index

    def v(self, x: float) -> int:
        return round(x * self.k)

    def rect(self, x, y, w, h, r, fill, stroke=None, width=0):
        self.d.rounded_rectangle(
            (self.v(x), self.v(y), self.v(x + w), self.v(y + h)), self.v(r), fill=fill,
            outline=stroke, width=self.v(width) if stroke else 0)

    def num(self, cx, baseline, text, size, fill):
        font = ImageFont.truetype(self.font_path, self.v(size), index=self.font_index)
        self.d.text((self.v(cx), self.v(baseline)), text, font=font, fill=fill, anchor="ms")

    def check(self, cx, cy, r):
        self.d.ellipse((self.v(cx - r), self.v(cy - r), self.v(cx + r), self.v(cy + r)), fill=GREEN)
        pts = [(self.v(207), self.v(237)), (self.v(221), self.v(251)), (self.v(247), self.v(223))]
        w = self.v(11)
        self.d.line(pts, fill=PAPER, width=w, joint="curve")
        for px, py in (pts[0], pts[-1]):   # 線の端を丸める
            self.d.ellipse((px - w / 2, py - w / 2, px + w / 2, py + w / 2), fill=PAPER)

    def done(self, size: int) -> Image.Image:
        return self.img.resize((size, size), Image.Resampling.LANCZOS)


def draw_full(size: int, font_path: str, font_index: int, edge: float = 5,
              radius: float = 64) -> Image.Image:
    """71px 以上（44px は縁を太く）：3枚の紙・番号・本文の線・チェック。"""
    p = Pen(size, font_path, font_index)
    p.rect(0, 0, 300, 300, radius, BG)
    p.rect(110, 40, 130, 160, 10, PAPER, EDGE, edge)
    p.num(222, 86, "3", 34, RED)
    p.rect(85, 70, 130, 160, 10, PAPER, EDGE, edge)
    p.num(197, 116, "2", 34, RED)
    p.rect(60, 100, 130, 160, 10, PAPER, EDGE, edge)
    p.num(172, 146, "1", 34, RED)
    if size >= 71:
        p.rect(78, 168, 80, 9, 4.5, LINE)
        p.rect(78, 190, 80, 9, 4.5, LINE)
        p.rect(78, 212, 56, 9, 4.5, LINE)
    p.check(226, 236, 38)
    return p.done(size)


def draw_small(size: int, font_path: str, font_index: int) -> Image.Image:
    """32px 以下：線を太くし、番号の代わりに赤い印を1つ置く。"""
    p = Pen(size, font_path, font_index)
    p.rect(0, 0, 300, 300, 64, BG)
    p.rect(122, 30, 140, 170, 14, PAPER, EDGE_SMALL, 16)
    p.rect(80, 70, 140, 170, 14, PAPER, EDGE_SMALL, 16)
    p.rect(38, 110, 140, 170, 14, PAPER, EDGE_SMALL, 16)
    p.rect(128, 126, 38, 38, 8, RED)
    return p.done(size)


def icon(size: int, font_path: str, font_index: int) -> Image.Image:
    if size <= 32:
        return draw_small(size, font_path, font_index)
    if size < 71:
        return draw_full(size, font_path, font_index, edge=9)
    return draw_full(size, font_path, font_index)


def main() -> None:
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    font_path = sys.argv[1]
    font_index = int(sys.argv[2]) if len(sys.argv) == 3 else 0
    OUT.mkdir(parents=True, exist_ok=True)
    for name, size in (("Square150x150Logo.png", 150), ("Square44x44Logo.png", 44),
                       ("StoreLogo.png", 50), ("AppTileIcon_300x300.png", 300),
                       ("AppTileIcon_71x71.png", 71)):
        icon(size, font_path, font_index).save(OUT / name, optimize=True)
    # ワイドタイル：水色の帯の中央に 150px のアイコン
    wide = Image.new("RGBA", (310, 150), BG)
    # （角を丸めると、背景と同じ色でも縁がうっすら線に見えるので、ここでは丸めない）
    wide.alpha_composite(draw_full(150, font_path, font_index, radius=0), ((310 - 150) // 2, 0))
    wide.save(OUT / "Wide310x150Logo.png", optimize=True)
    # exe 用の .ico：大きさごとに描き分けたものを入れる
    sizes = (16, 24, 32, 48, 64, 256)
    frames = [icon(s, font_path, font_index) for s in sizes]
    frames[-1].save(OUT / "app_icon.ico", sizes=[(s, s) for s in sizes], append_images=frames[:-1])
    print(f"書き出しました: {OUT}")


if __name__ == "__main__":
    main()
