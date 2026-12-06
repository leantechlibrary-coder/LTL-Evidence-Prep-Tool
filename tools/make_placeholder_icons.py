"""MSIX・Store 用の仮アイコンを作る（正式な絵ができたら packaging/assets/ の同名ファイルを差し替える）。

使い方:  uv run --with pillow==13.0.0 python tools/make_placeholder_icons.py <日本語フォント(.ttf/.otf/.ttc)>
Pillow はこのスクリプトだけで使い、アプリの依存には入れない。
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[1] / "packaging" / "assets"
BG = (227, 242, 253)       # #E3F2FD（選択行の色）
PAPER = (255, 255, 255)
EDGE = (176, 190, 197)
RED = (198, 40, 40)        # #C62828
SCALE = 4                  # 大きく描いて縮め、縁をなめらかにする


def draw_square(size: int, font_path: str, with_bg: bool = True) -> Image.Image:
    s = size * SCALE
    img = Image.new("RGBA", (s, s), BG + (255,) if with_bg else (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # 重なった紙を2枚（後ろは少しずらす）
    w, h = int(s * 0.56), int(s * 0.70)
    x0, y0 = int(s * 0.24), int(s * 0.14)
    off = int(s * 0.06)
    r = max(1, int(s * 0.03))
    d.rounded_rectangle((x0 + off, y0 + off, x0 + off + w, y0 + off + h), r, fill=PAPER, outline=EDGE,
                        width=max(1, s // 120))
    d.rounded_rectangle((x0, y0, x0 + w, y0 + h), r, fill=PAPER, outline=EDGE, width=max(1, s // 120))
    # 右上の証拠番号（「甲1」）
    font = ImageFont.truetype(font_path, int(s * 0.22))
    text = "甲1"
    tb = d.textbbox((0, 0), text, font=font)
    tx = x0 + w - (tb[2] - tb[0]) - int(s * 0.05)
    ty = y0 + int(s * 0.05) - tb[1]
    d.text((tx, ty), text, font=font, fill=RED)
    # 本文の行（小さいサイズでは省く）
    if size >= 71:
        for i in range(4):
            yy = y0 + int(h * (0.48 + i * 0.12))
            d.rounded_rectangle((x0 + int(w * 0.12), yy, x0 + int(w * (0.88 - 0.12 * (i == 3))),
                                 yy + max(1, int(s * 0.018))), max(1, int(s * 0.009)), fill=EDGE)
    return img.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    font = sys.argv[1]
    OUT.mkdir(parents=True, exist_ok=True)
    for name, size in (("Square150x150Logo.png", 150), ("Square44x44Logo.png", 44),
                       ("StoreLogo.png", 50), ("AppTileIcon_300x300.png", 300),
                       ("AppTileIcon_71x71.png", 71)):
        draw_square(size, font).save(OUT / name, optimize=True)
    wide = Image.new("RGBA", (310, 150), BG + (255,))
    wide.alpha_composite(draw_square(150, font), ((310 - 150) // 2, 0))
    wide.save(OUT / "Wide310x150Logo.png", optimize=True)
    # exe 用の .ico（Windows が使う大きさをそろえる）
    big = draw_square(256, font)
    big.save(OUT / "app_icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (256, 256)])
    print(f"書き出しました: {OUT}")


if __name__ == "__main__":
    main()
