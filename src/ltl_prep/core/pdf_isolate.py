"""抜き出したページだけのPDFから、抜き出していないページの中身を取り除く。

PDFの中では、ページどうしが部品でつながっていることがある。ページだけを抜き出しても、
つながった先（ほかの証拠の画像や文字）が、画面に出ないままファイルの中に付いてくる。

  - 画像などの置き場（Resources）を、全ページで1つにまとめているPDF（スキャナや結合ソフトの出力にある）
  - 入力欄の一覧から、ほかのページの入力欄をたどれるPDF
  - 印やボタンの「○ページ目へ移動」「表示を切り替える」などから、ほかのページ・注釈をたどれるPDF
  - 読み上げ用の文書の構造（タグ）や、XFA（入力欄全体の値を持つ、もう1つの書き方）があるPDF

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
    original = part.tobytes()
    cut = _cut_other_pages(part) + _cut_other_fields(part)
    data = part.tobytes(garbage=3, deflate=True)
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        n = _count_parts(doc)   # 下の clean は doc 自体も書き換えるので、先に数える
        lean = doc.tobytes(garbage=3, deflate=True, clean=True)   # 使っていない部品を Resources から外す
    with pymupdf.open(stream=lean, filetype="pdf") as doc:
        if _count_parts(doc) != n:   # 余分な部品がないPDF（ふつうはこちら）は、中身の書き方を変えない
            data, cut = lean, cut + 1
    if cut:
        with (pymupdf.open(stream=original, filetype="pdf") as before,
              pymupdf.open(stream=data, filetype="pdf") as after):
            if not _looks_same(before, after):
                raise IsolationError(
                    "分けたファイルに、ほかのページの中身が残るおそれがあるため、書き出しを止めました。"
                    "元のPDFを「Microsoft Print to PDF」などで印刷し直したPDFで、もう一度試してください。")
    return data


def _refs(value: str) -> list[int]:
    return [int(m) for m in _REF.findall(value)]


def _keys(doc, xref: int) -> set[str]:
    try:
        return set(doc.xref_get_keys(xref))
    except Exception:  # noqa: BLE001 — 辞書でないもの・壊れたもの
        return set()


def _annots(doc, page: int) -> list[int]:
    """ページに付いている注釈・入力欄。"""
    typ, value = doc.xref_get_key(doc.page_xref(page), "Annots")
    return _refs(doc.xref_object(_refs(value)[0]) if typ == "xref" else value)


def _cut_other_pages(doc) -> int:
    """抜き出していないページ・その注釈・読み上げ用の構造を空にする（移動先などから付いてきたもの）。
    戻り値は空にした数。"""
    keep = {doc.page_xref(i) for i in range(doc.page_count)}
    for i in range(doc.page_count):
        for xref in _annots(doc, i):
            keep |= {xref, *_refs(doc.xref_get_key(xref, "Popup")[1])}
    n = 0
    for xref in range(1, doc.xref_length()):
        if xref in keep or doc.xref_is_stream(xref):
            continue
        if _is_page_part(doc, xref, _keys(doc, xref)):
            doc.update_object(xref, EMPTY)
            n += 1
    return n


def _is_page_part(doc, xref: int, keys: set[str]) -> bool:
    """ページ・注釈・読み上げ用の構造か。/Type は省けることがあるので、持っているキーでも見分ける。"""
    kind = doc.xref_get_key(xref, "Type")[1] if "Type" in keys else ""
    return (kind in ("/Page", "/Annot", "/StructElem", "/StructTreeRoot")
            or not kind and (
                {"Subtype", "Rect"} <= keys                      # 注釈
                or {"S", "P"} <= keys                            # 読み上げ用の構造
                or ("Contents" in keys and "Subtype" not in keys   # ページ（注釈の /Contents は文面なので除く）
                    and doc.xref_get_key(xref, "Contents")[0] in ("xref", "array"))))


def _cut_other_fields(doc) -> int:
    """抜き出したページにない入力欄と、その値を取り除く。戻り値は取り除いた数。"""
    kids: dict[int, list[int]] = {}   # 残す入力欄と親 → その下に残すもの。0 はいちばん上の一覧
    for i in range(doc.page_count):
        for child in _annots(doc, i):
            while child:   # 親をたどる
                parent = next(iter(_refs(doc.xref_get_key(child, "Parent")[1])), 0)
                seen = parent in kids
                kids.setdefault(child, [])
                if child not in kids.setdefault(parent, []):
                    kids[parent].append(child)
                child = 0 if seen else parent

    def write_list(xref: int, key: str, refs: list[int]) -> None:
        doc.xref_set_key(xref, key, "[" + " ".join(f"{r} 0 R" for r in refs) + "]")

    n = 0
    for xref in range(1, doc.xref_length()):
        keys = _keys(doc, xref)
        if xref in kids:
            if "Kids" in keys:
                write_list(xref, "Kids", kids[xref])
        elif _is_field(doc, xref, keys):
            doc.update_object(xref, EMPTY)
            n += 1
    typ, value = doc.xref_get_key(doc.pdf_catalog(), "AcroForm")   # 入力欄の一覧
    if typ != "null":
        form, head = (_refs(value)[0], "") if typ == "xref" else (doc.pdf_catalog(), "AcroForm/")
        write_list(form, head + "Fields", [r for r in kids.get(0, []) if _is_field(doc, r, _keys(doc, r))])
        write_list(form, head + "CO", [])   # 計算の順番（分けた後は意味がない）
        doc.xref_set_key(form, head + "XFA", "null")   # 全ページの入力欄の値を持っている
    return n


def _is_field(doc, xref: int, keys: set[str]) -> bool:
    if "Subtype" in keys:
        return doc.xref_get_key(xref, "Subtype")[1] == "/Widget"
    return "FT" in keys or ("T" in keys and bool(keys & {"Kids", "Parent"}))


def _count_parts(doc) -> int:
    """ページや図の部品置き場（Resources）に並んでいる、画像・図・文字の形・模様などの数。"""
    n = 0
    for xref in range(1, doc.xref_length()):
        if "Resources" not in _keys(doc, xref):
            continue
        for kind in ("XObject", "Font", "Pattern", "Properties", "ExtGState"):
            typ, value = doc.xref_get_key(xref, f"Resources/{kind}")
            if typ == "dict":   # キーを数えるため、いったん別のオブジェクトにする
                box = doc.get_new_xref()
                doc.update_object(box, value)
                n += len(_keys(doc, box))
            elif typ == "xref":
                n += len(_keys(doc, _refs(value)[0]))
    return n


def _looks_same(a, b) -> bool:
    """全ページの見た目と、注釈・入力欄の数が同じか。"""
    for pa, pb in zip(a, b, strict=True):
        if [x[1] for x in pa.annot_xrefs()] != [x[1] for x in pb.annot_xrefs()]:
            return False
        zoom = CHECK_WIDTH / max(pa.rect.width, pa.rect.height, 1)
        x, y = (p.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False, colorspace=pymupdf.csRGB)
                for p in (pa, pb))
        if (x.width, x.height) != (y.width, y.height):
            return False
        if x.samples != y.samples and max(abs(m - n) for m, n in zip(x.samples, y.samples)) > CHECK_TOLERANCE:
            return False
    return True
