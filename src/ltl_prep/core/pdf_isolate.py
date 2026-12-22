"""抜き出したページだけのPDFから、抜き出していないページの中身を取り除く。

PDFの中では、ページどうしが部品でつながっていることがある。ページだけを抜き出しても、
つながった先（ほかの証拠の画像や文字）が、画面に出ないままファイルの中に付いてくる。

  - 画像などの置き場（Resources）を、全ページで1つにまとめているPDF（スキャナや結合ソフトの出力にある）
  - 入力欄の一覧から、ほかのページの入力欄をたどれるPDF
  - 印やボタンの「○ページ目へ移動」から、ほかのページをたどれるPDF

分けたPDFはそのまま相手方と裁判所に渡るので、書き出す前に必ず取り除く。
"""
from __future__ import annotations

import re

import pymupdf

_REF = re.compile(r"(\d+)\s+\d+\s+R\b")
EMPTY = "<<>>"          # 取り除いた後に置く空の辞書（参照だけが宙に浮かないように）
CHECK_WIDTH = 400       # 見た目が変わっていないかを比べるときの、ページの幅（画素）
CHECK_TOLERANCE = 8     # 画素の明るさの差がこれ以下なら同じとみなす（0〜255）


class IsolationError(RuntimeError):
    """ほかのページの中身を、見た目を変えずに取り除けなかった。メッセージは利用者に見せてよい文。"""


def isolated_bytes(part: pymupdf.Document) -> bytes:
    """抜き出したページだけの文書 part を、ほかのページの中身を除いて書き出す（part は中で書き換わる）。"""
    _cut_other_pages(part)
    _cut_other_fields(part)
    plain = part.tobytes(garbage=3, deflate=True)
    with pymupdf.open(stream=plain, filetype="pdf") as before:
        n = _count_parts(before)
        lean = before.tobytes(garbage=3, deflate=True, clean=True)   # 使っていない部品を Resources から外す
    with pymupdf.open(stream=lean, filetype="pdf") as after:
        if _count_parts(after) == n:
            return plain   # 余分な部品がないPDF（ふつうはこちら）は、中身の書き方を変えない
        with pymupdf.open(stream=plain, filetype="pdf") as before:
            if not _looks_same(before, after):
                raise IsolationError(
                    "分けたファイルに、ほかのページの中身が残るおそれがあるため、書き出しを止めました。"
                    "元のPDFを「Microsoft Print to PDF」などで印刷し直したPDFで、もう一度試してください。")
    return lean


def _refs(value: str) -> list[int]:
    return [int(m) for m in _REF.findall(value)]


def _keys(doc, xref: int) -> set[str]:
    try:
        return set(doc.xref_get_keys(xref))
    except Exception:  # noqa: BLE001 — 辞書でないもの・壊れたもの
        return set()


def _cut_other_pages(doc) -> None:
    """ページの並びにないページを空にする（移動先などから参照されて付いてきたもの）。"""
    pages = {doc.page_xref(i) for i in range(doc.page_count)}
    for xref in range(1, doc.xref_length()):
        if xref in pages or doc.xref_is_stream(xref) or not _keys(doc, xref):
            continue
        # /Type が書かれていないページもあるので、中身（/Contents が別オブジェクト）でも見分ける
        if (doc.xref_get_key(xref, "Type")[1] == "/Page"
                or doc.xref_get_key(xref, "Contents")[0] in ("xref", "array")):
            doc.update_object(xref, EMPTY)


def _cut_other_fields(doc) -> None:
    """抜き出したページにない入力欄と、その値を取り除く。"""
    kids: dict[int, list[int]] = {}   # 残す入力欄と親 → その下に残すもの。0 はいちばん上の一覧
    for i in range(doc.page_count):
        for xref in _refs(doc.xref_get_key(doc.page_xref(i), "Annots")[1]):
            child = xref
            while child:   # 親をたどる
                parent = next(iter(_refs(doc.xref_get_key(child, "Parent")[1])), 0)
                seen = parent in kids
                kids.setdefault(child, [])
                if child not in kids.setdefault(parent, []):
                    kids[parent].append(child)
                child = 0 if seen else parent

    def write_list(xref: int, key: str, refs: list[int]) -> None:
        doc.xref_set_key(xref, key, "[" + " ".join(f"{r} 0 R" for r in refs) + "]")

    for xref in range(1, doc.xref_length()):
        keys = _keys(doc, xref)
        if xref in kids:
            if "Kids" in keys:
                write_list(xref, "Kids", kids[xref])
        elif _is_field(doc, xref, keys):
            doc.update_object(xref, EMPTY)
    typ, value = doc.xref_get_key(doc.pdf_catalog(), "AcroForm")   # 入力欄の一覧
    if typ != "null":
        form, head = (_refs(value)[0], "") if typ == "xref" else (doc.pdf_catalog(), "AcroForm/")
        write_list(form, head + "Fields", [r for r in kids.get(0, []) if _is_field(doc, r, _keys(doc, r))])
        write_list(form, head + "CO", [])   # 計算の順番（分けた後は意味がない）


def _is_field(doc, xref: int, keys: set[str]) -> bool:
    if "Subtype" in keys:
        return doc.xref_get_key(xref, "Subtype")[1] == "/Widget"
    return "FT" in keys or ("T" in keys and bool(keys & {"Kids", "Parent"}))


def _count_parts(doc) -> int:
    """画像・図・模様の数。"""
    return sum(1 for x in range(1, doc.xref_length())
               if doc.xref_is_stream(x) and (doc.xref_get_key(x, "Subtype")[1] in ("/Image", "/Form")
                                             or doc.xref_get_key(x, "PatternType")[0] != "null"))


def _looks_same(a, b) -> bool:
    for pa, pb in zip(a, b, strict=True):
        zoom = CHECK_WIDTH / max(pa.rect.width, pa.rect.height, 1)
        x, y = (p.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False, colorspace=pymupdf.csRGB)
                for p in (pa, pb))
        if (x.width, x.height) != (y.width, y.height):
            return False
        if x.samples != y.samples and max(abs(m - n) for m, n in zip(x.samples, y.samples)) > CHECK_TOLERANCE:
            return False
    return True
