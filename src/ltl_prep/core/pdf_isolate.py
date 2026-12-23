"""抜き出したページだけのPDFから、抜き出していないページの中身を取り除く。

PDFの中では、ページどうしが部品でつながっていることがある。ページだけを抜き出しても、
つながった先（ほかの証拠の画像や文字）が、画面に出ないままファイルの中に付いてくる。

  - 画像などの置き場（Resources）を、全ページで1つにまとめているPDF（スキャナや結合ソフトの出力にある）
  - 入力欄の一覧から、ほかのページの入力欄をたどれるPDF
  - 印やボタンの「○ページ目へ移動」「表示を切り替える」などから、ほかのページ・注釈をたどれるPDF
  - 読み上げ用の文書の構造（タグ）や、XFA（入力欄全体の値を持つ、もう1つの書き方）があるPDF
  - 電子署名から、元の文書全体（しおりの見出し・添付ファイルなど）をたどれるPDF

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
    changed = _cut_other_pages(part) + _cut_other_fields(part) + _drop_unused_parts(part)
    data = part.tobytes(garbage=3, deflate=True)
    if changed:   # つながりのないPDF（ふつうはこちら）は、見た目を比べるまでもない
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
    """抜き出していないページ・その注釈・元の文書全体の情報を空にする（移動先や署名などから付いてきたもの）。
    戻り値は空にした数。"""
    keep = {doc.pdf_catalog()}
    for i in range(doc.page_count):
        xref = doc.page_xref(i)
        while xref and xref not in keep:   # ページと、それをまとめる親
            keep.add(xref)
            xref = next(iter(_refs(doc.xref_get_key(xref, "Parent")[1])), 0)
        for xref in _annots(doc, i):
            keep |= {xref, *_refs(doc.xref_get_key(xref, "Popup")[1])}
    n = 0
    for xref in range(1, doc.xref_length()):
        if xref in keep or doc.xref_is_stream(xref):
            continue
        if _is_document_part(doc, xref, _keys(doc, xref)):
            doc.update_object(xref, EMPTY)
            n += 1
    return n


_DOCUMENT_TYPES = {"/Catalog", "/Pages", "/Page", "/Annot", "/StructElem", "/StructTreeRoot", "/Outlines", "/Thread"}


def _is_document_part(doc, xref: int, keys: set[str]) -> bool:
    """文書全体・ページ・注釈・しおり・読み上げ用の構造か。/Type は省けることがあるので、持っているキーでも見分ける。"""
    if "Type" in keys:
        return doc.xref_get_key(xref, "Type")[1] in _DOCUMENT_TYPES

    def points(key: str) -> bool:   # 別のオブジェクトを指しているか
        return doc.xref_get_key(xref, key)[0] == "xref"

    return ({"Subtype", "Rect"} <= keys                               # 注釈
            or {"Title", "Parent"} <= keys                            # しおりの見出し
            or ("S" in keys and points("P") and doc.xref_get_key(xref, "S")[1] not in ("/MR", "/SR"))   # 構造（動画は除く）
            or ("I" in keys and points("F"))                          # 記事のつながり（題名を持つ）
            or ("Subtype" not in keys                                 # ページ（注釈の /Contents は文面なので除く）
                and doc.xref_get_key(xref, "Contents")[0] in ("xref", "array")))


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


# --- 使っていない部品を置き場（Resources）から外す ---
# 描画の命令には触らない。命令の中に名前が出てくる部品だけを、ページ（図・模様・文字）ごとの置き場に残す。

_KINDS = {"/XObject", "/Font", "/Pattern", "/Properties", "/ExtGState", "/Shading"}
_TOKEN = re.compile(r"\((?:\\.|[^\\)])*\)|<<|>>|[\[\]]|<[^<>]*>|/[^\s/<>\[\]()]*|[^\s/<>\[\]()]+", re.S)
_NAME = re.compile(rb"/([^\x00\s()<>\[\]{}/%]*)")


def _name(raw: bytes) -> bytes:
    """名前の #20 のような書き方を元の文字に直す。"""
    return re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m[1], 16)]), raw)


def _entries(text: str) -> list[tuple[str, str]]:
    """辞書の文字列 <</A 1 0 R/B<<…>>>> を、（名前, 値の文字列）に分ける。"""
    tokens = _TOKEN.findall(text)[1:-1]
    out, i = [], 0
    while i < len(tokens):
        name, start, depth = tokens[i], i + 1, 0
        i += 1
        while i < len(tokens):
            depth += (tokens[i] in ("<<", "[")) - (tokens[i] in (">>", "]"))
            i += 1
            if depth == 0:
                break
        if tokens[i:i + 2][1:] == ["R"]:   # 12 0 R は3つで1つの値
            i += 2
        out.append((name, " ".join(tokens[start:i])))
    return out


def _dict_text(doc, value: str) -> str:
    """値が参照なら、参照先の中身。"""
    ref = _REF.fullmatch(value)
    return doc.xref_object(int(ref[1]), compressed=True) if ref else value


def _own_streams(doc, xref: int, pages: dict[int, int]) -> list[bytes] | None:
    """その置き場を使う描画の命令。置き場を持つものでなければ None。"""
    if xref in pages:
        return [doc[pages[xref]].read_contents()]
    if doc.xref_is_stream(xref):   # 図・模様
        if doc.xref_get_key(xref, "Subtype")[1] == "/Image":
            return None
        return [doc.xref_stream(xref) or b""]
    if doc.xref_get_key(xref, "Subtype")[1] == "/Type3":   # 1文字ずつ図で描く文字
        glyphs = _refs(_dict_text(doc, doc.xref_get_key(xref, "CharProcs")[1]))
        return [doc.xref_stream(g) or b"" for g in glyphs]
    return None


def _drop_unused_parts(doc) -> int:
    """ページなどの置き場から、使っていない部品を外す。戻り値は直した置き場の数。"""
    pages = {doc.page_xref(i): i for i in range(doc.page_count)}
    n = 0
    for xref in range(1, doc.xref_length()):
        if "Resources" not in _keys(doc, xref):
            continue
        streams = _own_streams(doc, xref, pages)
        if streams is None:
            continue
        kinds = _entries(_dict_text(doc, doc.xref_get_key(xref, "Resources")[1]))
        parts = {kind: _entries(_dict_text(doc, value)) for kind, value in kinds if kind in _KINDS}
        used = _used_names(doc, streams, [e for entries in parts.values() for e in entries])
        if xref in pages:   # 置き場を持たない注釈の図は、ページの置き場を使う
            for a in _annots(doc, pages[xref]):
                looks = _refs(_dict_text(doc, doc.xref_get_key(a, "AP")[1]))
                used |= _used_names(doc, [b"/"], [("/", f"{x} 0 R") for x in looks])
        kept = {kind: [e for e in entries if _name(e[0][1:].encode()) in used] for kind, entries in parts.items()}
        if kept != parts:
            doc.xref_set_key(xref, "Resources", "<<" + "".join(
                f"{kind} <<{''.join(f'{k} {v}' for k, v in kept[kind])}>>" if kind in kept else f"{kind} {value}"
                for kind, value in kinds) + ">>")
            n += 1
    return n


def _used_names(doc, streams: list[bytes], entries: list[tuple[str, str]]) -> set[bytes]:
    """描画の命令に出てくる名前。使っている部品が自分の置き場を持たないときは、その中の名前も含む。"""
    used: set[bytes] = set()
    todo = [(_name(k[1:].encode()), value) for k, value in entries]
    while streams:
        for s in streams:
            used |= {_name(m) for m in _NAME.findall(s)}
        found = {_refs(value)[0] for k, value in todo if k in used and _refs(value)}
        todo = [e for e in todo if e[0] not in used]
        streams = [s for x in found if "Resources" not in _keys(doc, x) for s in _own_streams(doc, x, {}) or []]
    return used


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
