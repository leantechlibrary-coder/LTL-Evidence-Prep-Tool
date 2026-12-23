"""PDFのページから文字の行を取り出す（テキスト層。なければPCの中のOCR）。通信はしない。"""
from __future__ import annotations

from dataclasses import dataclass

import pymupdf

from ltl_prep.core.ocr_text import clean, compact, ocr_text
from ltl_prep.core.pdf_open import open_checked

MIN_TEXT_CHARS = 8
MAX_LINES = 400
SCAN_IMAGE_COVER = 0.85     # 画像がページのこの割合以上を覆えば、紙のスキャンとみなす
OCR_JOIN_GAP = 1.5          # 同じ高さで、この文字数分（箱の高さ×）より近い OCR の箱はつなげる


@dataclass(frozen=True)
class Line:
    text: str          # NFKC にそろえ、日本語の間の空白を除いたもの
    x0: float          # ページの幅・高さに対する割合（0〜1）
    y0: float
    x1: float
    y1: float
    size: float        # 文字の大きさ（ポイント。OCR は箱の高さからの見積もり）
    page: int = 0      # 0＝1ページ目、-1＝最終ページ
    conf: float | None = None   # OCR の確信度（テキスト層は None）


def _in_reading_order(lines: list[Line]) -> list[Line]:
    """上から下、左から右に並べる。行が多すぎるページは上から MAX_LINES 行まで。"""
    return sorted(lines, key=lambda ln: (round(ln.y0 * 200), ln.x0))[:MAX_LINES]


def _layer_lines(page, page_tag: int, flags: int | None) -> list[Line]:
    """文字層の行（見た目の向き・位置で）。"""
    w, h = page.rect.width or 1.0, page.rect.height or 1.0
    mat = page.rotation_matrix
    out = []
    for block in page.get_text("dict", flags=flags).get("blocks", ()):
        for line in block.get("lines", ()):
            spans = line.get("spans", ())
            t = clean("".join(sp.get("text", "") for sp in spans))
            if not t:
                continue
            r = pymupdf.Rect(line["bbox"]) * mat
            size = max((sp.get("size", 0.0) for sp in spans), default=0.0)
            out.append(Line(t, r.x0 / w, r.y0 / h, r.x1 / w, r.y1 / h, float(size), page_tag))
    return _in_reading_order(out)


def text_lines(page, page_tag: int = 0) -> list[Line]:
    """テキスト層の見える行。見えない文字（スキャナのOCR層）は除く。"""
    return _layer_lines(page, page_tag, pymupdf.TEXT_PRESERVE_WHITESPACE)


def hidden_lines(page) -> list[Line]:
    """スキャナが付けた見えない文字層の行。"""
    return _layer_lines(page, 0, None)


def page_profile(page) -> tuple[int, int, float]:
    """(見える文字の数, 見えない文字の数, 画像が覆う割合)。"""
    visible = invisible = 0
    try:
        for span in page.get_texttrace():
            n = sum(1 for ch in span.get("chars", ()) if ch[0] > 32)
            if span.get("type") == 3 or not span.get("opacity", 1):
                invisible += n
            else:
                visible += n
    except Exception:  # noqa: BLE001 — 読めない中身は文字なし扱い
        pass
    area = page.rect.width * page.rect.height or 1.0
    cover = 0.0
    try:
        for info in page.get_image_info():
            r = pymupdf.Rect(info["bbox"]) & page.rect
            cover = max(cover, (r.width * r.height) / area if not r.is_empty else 0.0)
    except Exception:  # noqa: BLE001
        pass
    return visible, invisible, cover


def is_scanned_page(page) -> bool:
    """紙をスキャンしたページか。画像がほぼ全面を覆い、見える文字がほとんどない。"""
    visible, _invisible, cover = page_profile(page)
    return cover >= SCAN_IMAGE_COVER and visible < MIN_TEXT_CHARS


def has_scanner_layer(page) -> bool:
    """スキャナが付けた見えない文字層があるか。"""
    visible, invisible, cover = page_profile(page)
    return cover >= SCAN_IMAGE_COVER and visible < MIN_TEXT_CHARS and invisible >= MIN_TEXT_CHARS


def _join_boxes(boxes: list[tuple]):
    """OCR が1行を2つの箱に分けたもの（「医療法人社団青葉会」「青葉クリニック」）をつなげる。

    boxes: (文字, x0, y0, x1, y1[, 確信度])。確信度は低い方を残す。
    """
    boxes = sorted(boxes, key=lambda b: b[1])   # 左から順に、右へつなげる
    out: list[list] = []
    for b in boxes:
        t, x0, y0, x1, y1 = b[:5]
        conf = b[5] if len(b) > 5 else 1.0
        hgt = y1 - y0
        for o in out:
            oh = o[4] - o[2]
            same_row = abs((o[2] + o[4]) / 2 - (y0 + y1) / 2) < min(hgt, oh) * 0.4
            if same_row and -min(hgt, oh) <= x0 - o[3] < max(hgt, oh) * OCR_JOIN_GAP:
                o[0] += " " + t
                o[3], o[2], o[4] = x1, min(o[2], y0), max(o[4], y1)
                o[5] = min(o[5], conf)
                break
        else:
            out.append([t, x0, y0, x1, y1, conf])
    return out


def ocr_lines(page, page_tag: int = 0, y_range: tuple[float, float] = (0.0, 1.0)) -> list[Line]:
    """PCの中のOCRで読んだ行。"""
    from ltl_prep.core import ocr
    w, h = page.rect.width or 1.0, page.rect.height or 1.0
    boxes = [(ln.text, *ln.rect, ln.confidence) for ln in ocr.read_page(page, y_range=y_range)
             if not ln.vertical]   # 縦書きは読み違いが多いので使わない
    return _in_reading_order([
        Line(ocr_text(t), x0 / w, y0 / h, x1 / w, y1 / h, (y1 - y0) * 0.8, page_tag, conf)
        for t, x0, y0, x1, y1, conf in _join_boxes(boxes)])


def page_lines(page, use_ocr: bool, page_tag: int = 0,
               y_range: tuple[float, float] = (0.0, 1.0)) -> tuple[list[Line], bool]:
    """ページの行と、OCR で読んだかどうか。y_range は OCR で読む上下の範囲。"""
    lines = text_lines(page, page_tag)
    enough = sum(len(compact(ln.text)) for ln in lines) >= MIN_TEXT_CHARS and not has_scanner_layer(page)
    if enough or not use_ocr:
        return lines, False
    return ocr_lines(page, page_tag, y_range), True


def page_text(path: str, max_chars: int = 2000) -> str:
    """1ページ目の文字（テキスト層。なければPC内のOCR）。AIに添えるため。"""
    from ltl_prep.core import ocr
    with open_checked(path, "読み取れません") as doc:
        lines, _ = page_lines(doc[0], ocr.available())
    return "\n".join(ln.text for ln in lines)[:max_chars]
