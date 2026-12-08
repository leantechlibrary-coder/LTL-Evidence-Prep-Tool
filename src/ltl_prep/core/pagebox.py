"""ページの範囲（MediaBox / CropBox）の食い違いを直す。

PDFの決まりでは、表示範囲（CropBox）のうち用紙（MediaBox）の外は表示されない。MuPDF の
page.rect も重なる部分だけを返す。ところが PyMuPDF の書き込み（insert_text・墨消しの注釈）は、
はみ出したままの CropBox を基準に座標を変換するため、page.rect で求めた位置とずれる。
スキャナや変換ソフトの出力にはこの食い違いを持つPDFがあり、証拠番号が用紙の外に入って
「右上から検出できません」になっていた（2026-12-07）。書き込む前にここで直す。
"""
from __future__ import annotations

import pymupdf


def fit_cropbox_to_mediabox(doc, page_no: int) -> bool:
    """ページの表示範囲（CropBox）が用紙（MediaBox）からはみ出していれば、重なる部分に直す。

    PDFの決まりでは、CropBox のうち MediaBox の外は表示されない（MuPDF の page.rect も
    重なる部分だけを返す）。ところが insert_text は、はみ出したままの CropBox を基準に
    座標を変換するため、表示上の右上を狙った刻印が見えない位置（用紙の外）に入る。
    これを避けるため、刻印する前に CropBox を見えている範囲そのものに直す。
    見た目（表示される範囲）は変わらない。直したら True。
    """
    page = doc[page_no]
    mb = page.mediabox                       # PDFの座標（下が原点）
    cb = page.cropbox                        # 上下が反転した座標（y = MediaBox上端 - PDFのy）
    crop_pdf = pymupdf.Rect(cb.x0, mb.y1 - cb.y1, cb.x1, mb.y1 - cb.y0)
    if mb.contains(crop_pdf):
        return False
    visible = crop_pdf & mb
    if visible.is_empty or visible.width < 1 or visible.height < 1:
        raise ValueError(f"{page_no + 1}ページ目の表示範囲（CropBox）が用紙の外にあり、処理できません。")
    doc.xref_set_key(page.xref, "CropBox",
                     f"[{visible.x0:g} {visible.y0:g} {visible.x1:g} {visible.y1:g}]")
    return True


# 画面用に1ページを描くときの画素数（幅×高さ）の上限。幅だけで拡大率を決めると、細長いページ
# （幅100pt・高さ14400pt など）で1ページ数百MBになるため（レビュー M3）
MAX_VIEW_PIXELS = 16_000_000


def view_zoom(rect, width: int, max_pixels: int = MAX_VIEW_PIXELS) -> float:
    """幅 width 画素に合わせる拡大率。ただし幅×高さが max_pixels を超えないように縮める。"""
    w, h = rect.width, rect.height
    if w <= 0 or h <= 0:
        return 1.0
    zoom = width / w
    if (w * zoom) * (h * zoom) > max_pixels:
        zoom = (max_pixels / (w * h)) ** 0.5
    return zoom
