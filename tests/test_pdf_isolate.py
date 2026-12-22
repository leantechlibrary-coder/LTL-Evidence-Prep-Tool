"""分けたPDFに、ほかのページの中身が（画面に出ないまま）残らないこと。

PDFの部品のつながり方ごとに小さなPDFを作り、出力の全オブジェクトを開いて、ほかのページの目印を探す。
"""
import pathlib

import pymupdf
import pytest

from ltl_prep.core import pdf_isolate, redact, split

MARKS = ("MARKONE", "MARKTWO", "MARKTHREE")


def _marks_in(path) -> set[int]:
    """ファイルのどこかに残っている目印（1〜3）。"""
    found = set()
    with pymupdf.open(str(path)) as doc:
        for x in range(1, doc.xref_length()):
            blob = doc.xref_object(x).encode() + ((doc.xref_stream(x) or b"") if doc.xref_is_stream(x) else b"")
            found |= {i for i, m in enumerate(MARKS, 1) if m.encode() in blob or m.encode().hex().encode() in blob}
    return found


def _text_pages():
    doc = pymupdf.open()
    for m in MARKS:
        doc.new_page(width=300, height=400).insert_text((40, 60), m)
    return doc


def _new(doc, body: str, stream: bytes | None = None) -> int:
    x = doc.get_new_xref()
    doc.update_object(x, body)
    if stream is not None:
        doc.update_stream(x, stream)
    return x


def _form_pages(where: str):
    """各ページが図（Form XObject）を1つずつ描く。図の置き場（Resources）は全ページで共有。"""
    doc = pymupdf.open()
    for _ in MARKS:
        doc.new_page(width=300, height=400)
    font = _new(doc, "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>")
    forms = [_new(doc, f"<</Type/XObject/Subtype/Form/BBox[0 0 300 400]/Resources<</Font<</F1 {font} 0 R>>>>>>",
                  f"BT /F1 20 Tf 40 300 Td ({m}) Tj ET".encode()) for m in MARKS]
    shared = _new(doc, "<</XObject<<" + "".join(f"/X{i} {x} 0 R" for i, x in enumerate(forms)) + ">>>>")
    if where == "parent":
        root = int(doc.xref_get_key(doc[0].xref, "Parent")[1].split()[0])
        doc.xref_set_key(root, "Resources", f"{shared} 0 R")
    for i, page in enumerate(doc):
        draw = f"/X{i} Do"
        if where == "page":
            doc.xref_set_key(page.xref, "Resources", f"{shared} 0 R")
        elif where == "parent":
            doc.xref_set_key(page.xref, "Resources", "null")
        else:   # 図の中の図
            outer = _new(doc, f"<</Type/XObject/Subtype/Form/BBox[0 0 300 400]/Resources {shared} 0 R>>",
                         draw.encode())
            doc.xref_set_key(page.xref, "Resources", f"<</XObject<</W {outer} 0 R>>>>")
            draw = "/W Do"
        doc.xref_set_key(page.xref, "Contents", f"{_new(doc, '<<>>', draw.encode())} 0 R")
    return doc


def _widget_pages():
    doc = pymupdf.open()
    for i, m in enumerate(MARKS):
        w = pymupdf.Widget()
        w.field_name, w.field_type, w.field_value = f"form.f{i}", pymupdf.PDF_WIDGET_TYPE_TEXT, m
        w.rect = pymupdf.Rect(40, 40, 200, 70)
        doc.new_page(width=300, height=400).add_widget(w)
    return doc


def _annot_pages(extra: str):
    """各ページの注釈が、次のページを指している。"""
    doc = _text_pages()
    pages = [p.xref for p in doc]
    made = []
    for i, xref in enumerate(pages):
        a = _new(doc, f"<</Type/Annot/Rect[10 10 40 40]{extra.replace('NEXT', f'{pages[(i + 1) % 3]} 0 R')}>>")
        doc.xref_set_key(xref, "Annots", f"[{a} 0 R]")
        made.append(f"{a} 0 R")
    if "/Widget" in extra:
        doc.xref_set_key(doc.pdf_catalog(), "AcroForm", f"<</Fields[{' '.join(made)}]>>")
    return doc


def _hide_pages():
    """各ページの印が、次のページの注釈（文面に目印）の表示を切り替える。"""
    doc = _text_pages()
    notes = [_new(doc, f"<</Type/Annot/Subtype/Text/Rect[50 50 70 70]/Contents({m})>>") for m in MARKS]
    for i, page in enumerate(doc):
        a = _new(doc, f"<</Type/Annot/Subtype/Stamp/Rect[10 10 40 40]/A<</S/Hide/T {notes[(i + 1) % 3]} 0 R>>>>")
        doc.xref_set_key(page.xref, "Annots", f"{_new(doc, f'[{a} 0 R {notes[i]} 0 R]')} 0 R")
    return doc


def _tagged_pages():
    """読み上げ用の構造に各ページの文面が入っていて、印の移動先が構造を指す。"""
    doc = _text_pages()
    root = _new(doc, "<<>>")
    elems = [_new(doc, f"<</S/P/P {root} 0 R/Pg {p.xref} 0 R/K 0/ActualText({m})>>") for p, m in zip(doc, MARKS)]
    doc.update_object(root, "<</Type/StructTreeRoot/K[" + " ".join(f"{e} 0 R" for e in elems) + "]>>")
    doc.xref_set_key(doc.pdf_catalog(), "StructTreeRoot", f"{root} 0 R")
    for page, e in zip(doc, elems):
        a = _new(doc, "<</Type/Annot/Subtype/Stamp/Rect[10 10 40 40]"
                      f"/A<</S/GoTo/D[{page.xref} 0 R/Fit]/SD[{e} 0 R/Fit]>>>>")
        doc.xref_set_key(page.xref, "Annots", f"[{a} 0 R]")
    return doc


def _xfa_pages():
    """入力欄の値が、入力欄とは別に XFA にもまとめて入っている。"""
    doc = _widget_pages()
    x = _new(doc, "<<>>", " ".join(MARKS).encode())
    form = doc.pdf_catalog()
    typ, value = doc.xref_get_key(form, "AcroForm")
    key = "AcroForm/XFA"
    if typ == "xref":
        form, key = int(value.split()[0]), "XFA"
    doc.xref_set_key(form, key, f"[(datasets) {x} 0 R]")
    return doc


def _marked_pages():
    """画像も図もないが、読み上げ用の文面（Properties）と文字の形（Type3）の置き場を全ページで共有。"""
    doc = _text_pages()
    fonts = []
    for m in MARKS:
        glyph = _new(doc, "<<>>", f"500 0 0 0 500 500 d1 0 0 500 500 re f % {m}".encode())
        fonts.append(_new(doc, "<</Type/Font/Subtype/Type3/FontBBox[0 0 500 500]/FontMatrix[.001 0 0 .001 0 0]"
                               f"/CharProcs<</a {glyph} 0 R>>/Encoding<</Differences[97/a]>>/FirstChar 97/LastChar 97"
                               "/Widths[500]/Resources<<>>>>"))
    shared = _new(doc, "<</Font<<" + "".join(f"/T{i} {f} 0 R" for i, f in enumerate(fonts)) + ">>/Properties<<"
                  + "".join(f"/P{i}<</ActualText({m})>>" for i, m in enumerate(MARKS)) + ">>>>")
    for i, page in enumerate(doc):
        draw = f"/Span /P{i} BDC BT /T{i} 30 Tf 40 300 Td (a) Tj ET EMC"
        doc.xref_set_key(page.xref, "Resources", f"{shared} 0 R")
        doc.xref_set_key(page.xref, "Contents", f"{_new(doc, '<<>>', draw.encode())} 0 R")
    return doc


CASES = {
    "文字だけ": _text_pages,
    "全ページで共有の置き場": lambda: _form_pages("page"),
    "親から継いだ置き場": lambda: _form_pages("parent"),
    "図の中の図": lambda: _form_pages("nested"),
    "入力欄": _widget_pages,
    "移動するボタン": lambda: _annot_pages("/Subtype/Widget/FT/Btn/Ff 65536/T(b)/A<</S/GoTo/D[NEXT/Fit]>>"),
    "移動する印": lambda: _annot_pages("/Subtype/Stamp/A<</S/GoTo/D[NEXT/Fit]>>"),
    "移動するリンク": lambda: _annot_pages("/Subtype/Link/Dest[NEXT/Fit]"),
    "独自の参照": lambda: _annot_pages("/Subtype/Text/Contents(x)/MyRef NEXT"),
    "ほかの注釈を切り替える印": _hide_pages,
    "読み上げ用の構造": _tagged_pages,
    "XFA": _xfa_pages,
    "画像のない共有の置き場": _marked_pages,
}


def _save(doc, path) -> str:
    doc.save(str(path))
    doc.close()
    return str(path)


@pytest.mark.parametrize("case", CASES)
def test_split_leaves_nothing_of_other_pages(tmp_path, case):
    src = _save(CASES[case](), tmp_path / "束.pdf")
    res = split.split_pdf(src, [1, 2])
    out = [pathlib.Path(res.output_dir) / f for f in res.files]
    assert [_marks_in(p) for p in out] == [{1}, {2}, {3}]
    with pymupdf.open(src) as before:   # 見た目は変わらない
        for page, path in zip(before, out):
            with pymupdf.open(str(path)) as after:
                assert after.page_count == 1
                assert after[0].get_pixmap().samples == page.get_pixmap().samples


@pytest.mark.parametrize("case", CASES)
def test_redact_leaves_nothing_of_the_page(tmp_path, case):
    src = _save(CASES[case](), tmp_path / "束.pdf")
    for no in range(3):
        res = redact.redact_pdf(src, [redact.Box(no, 38, 40, 60, 50)])
        assert _marks_in(res.output_file) == {1, 2, 3} - {no + 1}


def test_split_keeps_fields_usable(tmp_path):
    src = _save(_widget_pages(), tmp_path / "束.pdf")
    res = split.split_pdf(src, [1, 2])
    for i, f in enumerate(res.files):
        with pymupdf.open(str(pathlib.Path(res.output_dir) / f)) as doc:
            assert [(w.field_name, w.field_value) for w in doc[0].widgets()] == [(f"form.f{i}", MARKS[i])]


def test_split_keeps_annotation_with_text_in_another_object(tmp_path):
    """注釈の文面・添付が別オブジェクトに書かれていても、そのページの注釈は残す（ページと取り違えない）。"""
    doc = _text_pages()
    text, look = _new(doc, "(COMMENT)"), _new(
        doc, "<</Type/XObject/Subtype/Form/BBox[0 0 60 60]>>", b"0 0 60 60 re f")
    a = _new(doc, f"<</Subtype/Stamp/Rect[100 100 160 160]/Contents {text} 0 R/AP<</N {look} 0 R>>>>")
    doc.xref_set_key(doc[0].xref, "Annots", f"[{a} 0 R]")
    src = _save(doc, tmp_path / "束.pdf")
    res = split.split_pdf(src, [1])
    with pymupdf.open(src) as before, pymupdf.open(str(pathlib.Path(res.output_dir) / res.files[0])) as after:
        assert after[0].first_annot.info["content"] == "COMMENT"
        assert after[0].get_pixmap().samples == before[0].get_pixmap().samples


def test_split_stops_when_an_annotation_would_be_lost(tmp_path, monkeypatch):
    """見た目が同じでも、注釈が減っていたら止める。"""
    src = _save(_annot_pages("/Subtype/Stamp/A<</S/GoTo/D[NEXT/Fit]>>"), tmp_path / "束.pdf")
    real = pdf_isolate._cut_other_pages

    def cut_too_much(doc):
        doc.xref_set_key(doc.page_xref(0), "Annots", "[]")
        return real(doc)

    monkeypatch.setattr(pdf_isolate, "_cut_other_pages", cut_too_much)
    with pytest.raises(pdf_isolate.IsolationError):
        split.split_pdf(src, [1])


def test_split_keeps_plain_pdf_as_it_was(tmp_path):
    """余分な部品がないPDFは、中身の書き方を変えない（描画の命令がそのまま）。"""
    src = _save(_text_pages(), tmp_path / "束.pdf")
    res = split.split_pdf(src, [])
    with pymupdf.open(src) as a, pymupdf.open(str(pathlib.Path(res.output_dir) / res.files[0])) as b:
        assert [p.read_contents() for p in a] == [p.read_contents() for p in b]


def test_split_stops_when_look_would_change(tmp_path, monkeypatch):
    """取り除くと見た目が変わるときは、残したまま書き出さずに止める。"""
    src = _save(_form_pages("page"), tmp_path / "束.pdf")
    monkeypatch.setattr(pdf_isolate, "_looks_same", lambda a, b: False)
    with pytest.raises(pdf_isolate.IsolationError, match="書き出しを止めました"):
        split.split_pdf(src, [1])
    assert not list((tmp_path / "束_書証準備").rglob("*.pdf"))
