"""ファイル名変換（kosho / rename / rename_input）のテスト。
移植元 LTL-Evidence-Filename-Tool の tests/test_rename_mcp.py から、MCP を通さない形に移したもの。"""
import csv
import os
import re
import zipfile

import pymupdf
import pytest

from ltl_prep.core import kosho, rename
from ltl_prep.core import rename_input as RI


# ---- ヘルパ ----

def _make_xlsx(path, rows):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(list(r))
    wb.save(str(path))


def _make_csv(path, rows, encoding="utf-8-sig"):
    with open(path, "w", newline="", encoding=encoding) as f:
        w = csv.writer(f)
        for r in rows:
            w.writerow(list(r))


def _make_docx(path, rows):
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

    def tc(t):
        return f"<w:tc><w:p><w:r><w:t>{t}</w:t></w:r></w:p></w:tc>"

    def tr(cells):
        return "<w:tr>" + "".join(tc(c) for c in cells) + "</w:tr>"

    body = "".join(tr(r) for r in rows)
    doc = (f'<?xml version="1.0"?><w:document xmlns:w="{W}"><w:body>'
           f"<w:tbl>{body}</w:tbl></w:body></w:document>")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", doc)


def _counts(plans):
    out = {}
    for p in plans:
        out[p.status] = out.get(p.status, 0) + 1
    return out


# ---- ファイル名生成の安全性 ----

def test_sanitize_hyoumoku_strips_separators_and_controls():
    s = kosho.sanitize_hyoumoku('契約\\..\\書:*?"<>|/x')
    assert "\\" not in s and "/" not in s and ":" not in s
    assert kosho.sanitize_hyoumoku("契約\x00書\n\t") == "契約書"
    name = kosho.build_filename(kosho.Kosho("甲", 1), '..\\..\\evil/名')
    assert name.startswith("甲001") and "/" not in name and "\\" not in name


def test_sanitize_hyoumoku_drops_trailing_dots():
    assert kosho.build_filename(kosho.Kosho("甲", 1), "領収書...") == "甲001 領収書.pdf"


def test_execute_containment_guard_blocks_escape(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    p = rename.Plan(rename.STATUS_RENAME, kosho.Kosho("甲", 1), "x",
                    str(src / "dummy.pdf"), "dummy.pdf", "../escape.pdf")
    results, out_dir = rename.execute([p], str(src))
    assert results[0][1] is False
    assert not (tmp_path / "escape.pdf").exists()


# ---- 貼り付けパーサ ----

def test_parse_pasted_recovers_newline_mangled_pairs():
    mangled = "甲1\n賃貸借契約書\n甲2\n重要事項説明書\n甲3\n解除通知書"
    assert RI.parse_pasted(mangled) == [
        ("甲1", "賃貸借契約書"), ("甲2", "重要事項説明書"), ("甲3", "解除通知書"),
    ]


def test_parse_pasted_tab_and_space_unaffected():
    assert RI.parse_pasted("甲1\t契約書\n甲2\t請求書") == [("甲1", "契約書"), ("甲2", "請求書")]
    assert RI.parse_pasted("甲1 契約書\n甲2 請求書") == [("甲1", "契約書"), ("甲2", "請求書")]


def test_parse_pasted_no_false_recovery():
    assert RI.parse_pasted("甲1\n甲2\n甲3") == [("甲1", ""), ("甲2", ""), ("甲3", "")]
    assert RI.parse_pasted("甲1\n契約書\n甲2") == [("甲1", ""), ("甲2", "")]


# ---- 号証の解析と正規形 ----

def test_canonical_filename_format():
    assert kosho.build_filename(kosho.Kosho("甲", 5), "標目") == "甲005 標目.pdf"
    assert kosho.build_filename(kosho.Kosho("甲", 1, branch=2), "見積") == "甲001-2 見積.pdf"
    assert kosho.build_filename(kosho.Kosho("乙", 1, kigou="A"), "契約") == "乙A001 契約.pdf"


def test_parse_kosho_contract_and_tilde_fix():
    assert kosho.parse_kosho("甲005 標目.pdf").key() == ("甲", "", 5, None)
    assert kosho.parse_kosho("乙A001-1 契約.pdf").key() == ("乙", "A", 1, 1)
    assert kosho.parse_kosho("甲005 取引明細（令和5年～6年）.pdf").key() == ("甲", "", 5, None)
    assert kosho.parse_kosho("甲001-1~2 一括.pdf") is None
    assert kosho.parse_kosho("メモ.pdf") is None


# ---- 計画と実行 ----

def test_plan_does_not_write(rename_dir):
    d, tmpl = rename_dir
    plans = rename.build_plan(str(d), RI.parse_pasted(tmpl))
    assert _counts(plans) == {rename.STATUS_RENAME: 3}
    assert plans[0].new_name.startswith("甲001")
    assert sorted(p.name for p in d.parent.iterdir()) == ["rename_src"]


def test_execute_outputs_and_source_intact(rename_dir):
    d, tmpl = rename_dir
    before = {p.name: p.read_bytes() for p in d.iterdir()}
    plans = rename.build_plan(str(d), RI.parse_pasted(tmpl))
    results, out_dir = rename.execute(plans, str(d))
    assert all(ok for _, ok, _ in results) and len(results) == 3
    assert os.path.basename(out_dir) == d.name + "_提出用"
    assert sorted(os.listdir(out_dir)) == ["乙A001 契約書.pdf", "甲001 請求書.pdf", "甲002 領収書.pdf"]
    assert {p.name: p.read_bytes() for p in d.iterdir()} == before   # 原本不変


def test_execute_twice_makes_new_folder(rename_dir):
    d, tmpl = rename_dir
    plans = rename.build_plan(str(d), RI.parse_pasted(tmpl))
    _, out1 = rename.execute(plans, str(d))
    _, out2 = rename.execute(plans, str(d))
    assert out1 != out2 and out2.endswith("_提出用_2")


def test_missing_pdf_is_warning(rename_dir):
    d, tmpl = rename_dir
    plans = rename.build_plan(str(d), RI.parse_pasted(tmpl + "甲9\t存在しない\n"))
    assert _counts(plans)[rename.STATUS_NO_PDF] == 1
    results, _ = rename.execute(plans, str(d))
    assert len(results) == 3 and all(ok for _, ok, _ in results)


def test_duplicate_record_is_collision(rename_dir):
    d, _ = rename_dir
    plans = rename.build_plan(str(d), [("甲1", "請求書"), ("甲1", "請求書2")])
    assert _counts(plans)[rename.STATUS_COLLISION] == 1


def test_branch_bundle_merges(branch_dir):
    plans = rename.build_plan(str(branch_dir), RI.parse_pasted("甲1-1~2\t診断書\n"))
    results, out_dir = rename.execute(plans, str(branch_dir))
    assert [ok for _, ok, _ in results] == [True]
    merged = os.path.join(out_dir, "甲001-1~2 診断書.pdf")
    with pymupdf.open(merged) as doc:
        assert doc.page_count == 2


def test_branch_bundle_with_gap_is_not_merged(branch_dir):
    plans = rename.build_plan(str(branch_dir), RI.parse_pasted("甲1-1~3\t診断書\n"))
    assert plans[0].status == rename.STATUS_NO_PDF and "欠番" in plans[0].current_name


def test_corrupt_pdf_fails_alone(branch_dir):
    (branch_dir / "甲001-2.pdf").write_bytes(b"not a pdf")
    plans = rename.build_plan(str(branch_dir), RI.parse_pasted("甲1-1~2\t診断書\n甲1-1\t単独\n"))
    results, _ = rename.execute(plans, str(branch_dir))
    oks = sorted(ok for _, ok, _ in results)
    assert oks == [False, True]


# ---- 証拠説明書ファイルの読み取り ----

_EVIDENCE_ROWS = [
    ["※注記行（民訴231条の2 …）"],
    ["号証", "標　目", "作成者"],
    ["甲1", "賃貸借契約書", "○○不動産"],
    ["甲2", "重要事項説明書", "○○不動産"],
    ["乙A1", "契約書", "被告"],
]
_EXPECT = [("甲1", "賃貸借契約書"), ("甲2", "重要事項説明書"), ("乙A1", "契約書")]


def test_source_read_xlsx(tmp_path):
    p = tmp_path / "証拠説明書.xlsx"
    _make_xlsx(p, _EVIDENCE_ROWS)
    assert RI.read_records(str(p)) == _EXPECT


def test_source_read_csv_utf8_and_cp932(tmp_path):
    p1 = tmp_path / "u.csv"
    _make_csv(p1, _EVIDENCE_ROWS, encoding="utf-8-sig")
    assert RI.read_records(str(p1)) == _EXPECT
    p2 = tmp_path / "s.csv"
    _make_csv(p2, [["号証", "標目"], ["甲1", "診断書"]], encoding="cp932")
    assert RI.read_records(str(p2)) == [("甲1", "診断書")]


def test_source_read_docx(tmp_path):
    p = tmp_path / "証拠説明書.docx"
    _make_docx(p, _EVIDENCE_ROWS)
    assert RI.read_records(str(p)) == _EXPECT


def test_source_read_unsupported_and_missing(tmp_path):
    txt = tmp_path / "a.txt"
    txt.write_text("x")
    with pytest.raises(ValueError):
        RI.read_records(str(txt))
    with pytest.raises(ValueError):
        RI.read_records(str(tmp_path / "no_such.xlsx"))


def test_skipped_pdfs_are_in_kosho_order(tmp_path):
    from conftest import make_pdf
    from ltl_prep.core.rename import STATUS_NOT_IN_TEMPLATE, build_plan
    for n in ("甲010.pdf", "甲002.pdf", "甲001-2.pdf", "甲001-1.pdf", "乙001.pdf"):
        make_pdf(tmp_path / n)
    plans = build_plan(str(tmp_path), [("甲99", "x")])
    skipped = [p.current_name for p in plans if p.status == STATUS_NOT_IN_TEMPLATE]
    assert skipped == ["甲001-1.pdf", "甲001-2.pdf", "甲002.pdf", "甲010.pdf", "乙001.pdf"]


def test_same_kosho_twice_is_collision_not_silent(tmp_path):
    """同じ号証と読めるPDFが2つ以上あれば、黙って1つを選ばずに重複にする（レビュー H3）。"""
    for name in ("甲001.pdf", "甲1 旧版の契約書.pdf", "甲第1号証.pdf", "甲002.pdf"):
        doc = pymupdf.open(); doc.new_page(); doc.save(str(tmp_path / name)); doc.close()
    plans = rename.build_plan(str(tmp_path), [("甲1", "売買契約書"), ("甲2", "領収書")])
    col = [p for p in plans if p.status == rename.STATUS_COLLISION]
    assert len(col) == 1 and not col[0].will_output
    assert "甲第1号証.pdf" in col[0].current_name and "甲001.pdf" in col[0].current_name
    assert [p.new_name for p in plans if p.will_output] == ["甲002 領収書.pdf"]


def test_same_kosho_without_record_lists_all_files(tmp_path):
    for name in ("甲001.pdf", "甲第1号証.pdf"):
        doc = pymupdf.open(); doc.new_page(); doc.save(str(tmp_path / name)); doc.close()
    plans = rename.build_plan(str(tmp_path), [])
    assert sorted(p.current_name for p in plans if p.status == rename.STATUS_NOT_IN_TEMPLATE) == \
        ["甲001.pdf", "甲第1号証.pdf"]


def test_huge_numbers_do_not_crash_or_explode(tmp_path):
    """5000桁の号証・1億件の範囲で落ちない・固まらない（レビュー M1・M2）。"""
    from ltl_prep.core.kosho import parse_cell, parse_kosho
    assert parse_kosho("甲" + "1" * 5000) is None
    assert parse_cell("甲" + "1" * 5000 + "\t契約書") is None
    plans = rename.build_plan(str(tmp_path), [("甲2-1~30000000", "束"), ("甲3-5~2", "逆")])
    assert [p.status for p in plans] == [rename.STATUS_NO_PDF, rename.STATUS_NO_PDF]
    assert "広すぎる" in plans[0].current_name


def test_date_after_hyphen_is_not_branch():
    """「甲1-2023年…」の 2023、「甲3 の10月分…」の 10 を枝番と読まない（レビュー M7）。"""
    from ltl_prep.core.kosho import parse_kosho
    k = parse_kosho("甲1-2023年12月1日付契約書")
    assert (k.number, k.branch) == (1, None)
    k = parse_kosho("甲3 の10月分請求書")
    assert (k.number, k.branch) == (3, None)
    assert parse_kosho("甲003-2 領収書").branch == 2
    assert parse_kosho("甲003-2.pdf").branch == 2
    assert parse_kosho("甲第3号証の12").branch == 12


def test_xlsx_with_huge_declared_range_reads_quickly(tmp_path):
    """A1 と XFD1048576 にだけ値がある xlsx でもメモリを使い切らない（レビュー H5）。"""
    import openpyxl
    from ltl_prep.core import rename_input
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "号証"; ws["B1"] = "標目"; ws["A2"] = "甲1"; ws["B2"] = "契約書"
    ws["XFD1048576"] = "x"
    path = tmp_path / "bomb.xlsx"
    wb.save(path)
    assert rename_input.read_records(str(path)) == [("甲1", "契約書")]


def test_pdf_extras_and_strip_metadata(tmp_path):
    """作成者などの情報・添付・注釈を知らせ、選べば作成者などの情報だけ消す（レビュー M8）。"""
    src_dir = tmp_path / "src"; src_dir.mkdir()
    doc = pymupdf.open(); p = doc.new_page()
    p.add_text_annot((50, 50), "メモ")
    doc.embfile_add("a.txt", b"x")
    doc.set_metadata({"author": "担当 太郎", "title": "依頼者名_陳述書下書き.docx"})
    doc.save(str(src_dir / "甲001.pdf")); doc.close()
    path = str(src_dir / "甲001.pdf")
    assert rename.pdf_extras(path) == ["作成者などの情報", "添付ファイル", "注釈"]
    plans = rename.build_plan(str(src_dir), [("甲1", "契約書")])
    results, out_dir = rename.execute(plans, str(src_dir), strip_metadata=True)
    assert results[0][1]
    with pymupdf.open(os.path.join(out_dir, "甲001 契約書.pdf")) as out:
        assert not out.metadata.get("author") and not out.metadata.get("title")
        assert out.embfile_count() == 1 and out[0].first_annot is not None


def _strip_one(tmp_path, doc) -> tuple[str, str]:
    """1件のPDFを「作成者などの情報を消す」で書き出す。戻り値は（元, 書き出したもの）のパス。"""
    src_dir = tmp_path / "src"; src_dir.mkdir()
    path = str(src_dir / "甲001.pdf")
    doc.save(path); doc.close()
    results, out_dir = rename.execute(rename.build_plan(str(src_dir), [("甲1", "契約書")]), str(src_dir),
                                      strip_metadata=True)
    assert results[0][1]
    return path, os.path.join(out_dir, "甲001 契約書.pdf")


def _everything(path) -> str:
    """PDFの全オブジェクトの中身をつないだもの。"""
    with pymupdf.open(path) as doc:
        return "".join(doc.xref_object(x) + ((doc.xref_stream(x) or b"").decode("latin-1") if doc.xref_is_stream(x)
                                             else "") for x in range(1, doc.xref_length()))


@pytest.mark.parametrize("where", ["info", "page", "nested", "pieceinfo"])
def test_hidden_author_info_is_found_and_removed(tmp_path, where):
    """文書の決まった欄（作成者・タイトル）以外に書かれた情報も、知らせて消す。"""
    doc = pymupdf.open()
    page = doc.new_page()
    x = doc.get_new_xref()
    if where == "info":   # Word などが書く会社名の欄
        doc.update_object(x, "<</Author()/Company(OFFICENAME)>>")
        doc.xref_set_key(-1, "Info", f"{x} 0 R")
    elif where in ("page", "nested"):   # nested は、貼り付けた図などに付くもの
        doc.update_object(x, "<</Type/Metadata/Subtype/XML>>")
        doc.update_stream(x, b"<x>OFFICENAME</x>")
        key, value = ("Metadata", f"{x} 0 R") if where == "page" else (
            "Resources", f"<</Properties<</MC0<</Metadata {x} 0 R/Kept(yes)>>>>>>")
        doc.xref_set_key(page.xref, key, value)
    else:
        doc.update_object(x, "<</App<</Private(OFFICENAME)>>>>")
        doc.xref_set_key(page.xref, "PieceInfo", f"{x} 0 R")
    src, out = _strip_one(tmp_path, doc)
    assert rename.pdf_extras(src) == ["作成者などの情報"] and "OFFICENAME" in _everything(src)
    assert rename.pdf_extras(out) == [] and "OFFICENAME" not in _everything(out)


def test_dates_and_producer_alone_are_not_author_info(tmp_path):
    doc = pymupdf.open(); doc.new_page()
    doc.set_metadata({"producer": "Scanner", "creationDate": "D:20240101000000"})
    doc.save(str(tmp_path / "a.pdf")); doc.close()
    assert rename.pdf_extras(str(tmp_path / "a.pdf")) == []


@pytest.mark.parametrize("info, expected", [("99 0 R", []), ("<</Author(OFFICENAME)>>", ["作成者などの情報"]),
                                            ("<</Company null>>", [])])
def test_unusual_info_is_handled(tmp_path, info, expected):
    """情報の欄が、ない所を指していたり、末尾に直接書かれていたりしても、止まらずに消す。"""
    doc = pymupdf.open(); doc.new_page()
    if "null" in info:
        x = doc.get_new_xref(); doc.update_object(x, info); info = f"{x} 0 R"
    doc.xref_set_key(-1, "Info", info)
    src, out = _strip_one(tmp_path, doc)
    assert rename.pdf_extras(src) == expected and rename.pdf_extras(out) == []
    assert b"OFFICENAME" not in open(out, "rb").read()


def test_comment_that_mentions_a_script_is_left_alone(tmp_path):
    """注釈の文面に「/S/JavaScript」と書いてあるだけなら、知らせず、書き換えない。"""
    doc = pymupdf.open()
    x = doc.get_new_xref()
    doc.update_object(x, r"<</Type/Annot/Subtype/Text/Rect[0 0 9 9]/Contents(memo \(1\) /S/JavaScript /JS(a) found)>>")
    doc.xref_set_key(doc.new_page().xref, "Annots", f"[{x} 0 R]")
    src, out = _strip_one(tmp_path, doc)
    assert rename.pdf_extras(src) == ["注釈"]
    with pymupdf.open(out) as d:
        assert d[0].first_annot.info["content"] == "memo (1) /S/JavaScript /JS(a) found"


def test_script_beside_another_action_is_removed(tmp_path):
    """動画の再生の動作に添えて書かれた JavaScript も見つけて消す。"""
    doc = pymupdf.open()
    x = doc.get_new_xref()
    doc.update_object(x, "<</Type/Annot/Subtype/Screen/Rect[0 0 9 9]/A<</S/Rendition/OP 0/JS(app.alert)>>>>")
    doc.xref_set_key(doc.new_page().xref, "Annots", f"[{x} 0 R]")
    src, out = _strip_one(tmp_path, doc)
    assert "JavaScript・自動の動作" in rename.pdf_extras(src)
    assert "JavaScript・自動の動作" not in rename.pdf_extras(out) and "app.alert" not in _everything(out)


def test_script_in_directly_written_annotation_is_removed(tmp_path):
    """別オブジェクトにせず、ページの中に直接書かれた注釈のスクリプトも消す（注釈は残す）。"""
    doc = pymupdf.open()
    doc.xref_set_key(doc.new_page().xref, "Annots",
                     "[<</Type/Annot/Subtype/Square/Rect[0 0 99 99]/A<</S/JavaScript/JS(app.alert(1))>>>>]")
    src, out = _strip_one(tmp_path, doc)
    assert "JavaScript・自動の動作" in rename.pdf_extras(src)
    assert "JavaScript・自動の動作" not in rename.pdf_extras(out) and "/JavaScript" not in _everything(out)
    assert "app.alert" not in _everything(out)
    assert "/Square" in _everything(out)


def _make_pdf_with_scripts(path, indirect_names=False):
    """JavaScript・自動の動作を、あちこちに仕込んだPDF（注釈・リンク・入力欄・添付も持つ）。"""
    doc = pymupdf.open()
    page = doc.new_page()
    page.add_text_annot((50, 50), "メモ")
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(50, 100, 150, 120),
                      "uri": "https://example.com/"})
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(50, 140, 150, 160),
                      "uri": "https://example.com/launch"})
    w = pymupdf.Widget()
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w.field_name = "f1"
    w.rect = pymupdf.Rect(200, 50, 300, 70)
    w.field_value = "x"
    widget_xref = page.add_widget(w).xref
    cat = doc.pdf_catalog()
    js = doc.get_new_xref()
    doc.update_object(js, "<</S/JavaScript/JS(app.alert(1))>>")
    doc.xref_set_key(cat, "OpenAction", f"{js} 0 R")
    if indirect_names:
        names = doc.get_new_xref()
        doc.update_object(names, "<</JavaScript <</Names [(a) <</S/JavaScript/JS(app.alert(2))>>]>>>>")
        doc.xref_set_key(cat, "Names", f"{names} 0 R")
    else:
        doc.xref_set_key(cat, "Names", "<</JavaScript <</Names [(a) <</S/JavaScript/JS(app.alert(2))>>]>>>>")
    doc.embfile_add("a.txt", b"x")   # /Names を作ったあとに足す（/Names の中に一緒に入る）
    doc.xref_set_key(page.xref, "AA", "<</O <</S/JavaScript/JS(app.alert(3))>>>>")
    doc.xref_set_key(widget_xref, "AA", "<</K <</S/JavaScript/JS(app.alert(4))>>>>")
    launch = [a[0] for a in page.annot_xrefs()
              if a[1] == pymupdf.PDF_ANNOT_LINK and "/launch" in doc.xref_object(a[0], compressed=True)]
    assert len(launch) == 1
    doc.xref_set_key(launch[0], "A", "<</S/Launch/F(calc.exe)>>")
    annot_count = len(page.annot_xrefs())
    doc.save(str(path))
    doc.close()
    return annot_count


# 値が null のキーは、PDFでは書いていないのと同じ。
_SCRIPT_MARK = re.compile(r"/(?:JavaScript|Launch|AA|OpenAction)(?![A-Za-z0-9#+_.-])(?!\s*null\b)")


def _script_marks(doc):
    """PDFの中に残っている、JavaScript・自動の動作の印（見つかったオブジェクトの番号と中身の頭）。"""
    marks = []
    for x in range(1, doc.xref_length()):
        try:
            obj = doc.xref_object(x, compressed=True)
        except Exception:  # noqa: BLE001
            continue
        if _SCRIPT_MARK.search(obj):
            marks.append(f"{x}: {obj[:200]}")
    return marks


@pytest.mark.parametrize("indirect_names", [False, True])
def test_strip_removes_scripts_but_keeps_annots_and_attachments(tmp_path, indirect_names):
    """「作成者などの情報を消す」で、JavaScript・自動の動作も消す。注釈・リンク・入力欄・添付は残す。"""
    src_dir = tmp_path / "src"; src_dir.mkdir()
    path = str(src_dir / "甲001.pdf")
    annot_count = _make_pdf_with_scripts(path, indirect_names)
    assert rename.pdf_extras(path) == ["添付ファイル", "注釈", "JavaScript・自動の動作"]
    plans = rename.build_plan(str(src_dir), [("甲1", "契約書")])
    results, out_dir = rename.execute(plans, str(src_dir), strip_metadata=True)
    assert results[0][1]
    out_path = os.path.join(out_dir, "甲001 契約書.pdf")
    assert rename.pdf_extras(out_path) == ["添付ファイル", "注釈"]
    with pymupdf.open(out_path) as out:
        assert _script_marks(out) == []
        page = out[0]
        assert len(page.annot_xrefs()) == annot_count
        assert page.first_annot is not None and out.embfile_count() == 1
        assert any(lk.get("uri") == "https://example.com/" for lk in page.get_links())
        assert [wd.field_name for wd in page.widgets()] == ["f1"]
    with pymupdf.open(path) as src:   # 元ファイルは変えない
        assert _script_marks(src)


def test_keep_leaves_scripts_as_is(tmp_path):
    """「そのまま書き出す」では何も消さない。"""
    src_dir = tmp_path / "src"; src_dir.mkdir()
    _make_pdf_with_scripts(src_dir / "甲001.pdf")
    plans = rename.build_plan(str(src_dir), [("甲1", "契約書")])
    results, out_dir = rename.execute(plans, str(src_dir), strip_metadata=False)
    assert results[0][1]
    assert "JavaScript・自動の動作" in rename.pdf_extras(os.path.join(out_dir, "甲001 契約書.pdf"))


def test_harmless_open_action_and_links_are_not_flagged(tmp_path):
    """開いたときにページへ移動するだけの設定や、普通のリンクは JavaScript・自動の動作として扱わない。"""
    for i, open_action in enumerate(["[{page} 0 R /Fit]", "<</S/GoTo/D[{page} 0 R /Fit]>>"]):
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(50, 100, 150, 120),
                          "uri": "https://example.com/"})
        page.insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(50, 140, 150, 160), "page": 0})
        doc.xref_set_key(doc.pdf_catalog(), "OpenAction", open_action.format(page=page.xref))
        path = str(tmp_path / f"a{i}.pdf")
        doc.save(path)
        doc.close()
        assert "JavaScript・自動の動作" not in rename.pdf_extras(path)


def test_merge_with_strip_removes_scripts(branch_dir):
    """枝番束を結合するときも、「作成者などの情報を消す」なら JavaScript・自動の動作を消す。"""
    for name in ("甲001-1.pdf", "甲001-2.pdf"):
        os.remove(branch_dir / name)
        _make_pdf_with_scripts(branch_dir / name)
    plans = rename.build_plan(str(branch_dir), RI.parse_pasted("甲1-1~2\t診断書\n"))
    results, out_dir = rename.execute(plans, str(branch_dir), strip_metadata=True)
    assert results[0][1]
    with pymupdf.open(os.path.join(out_dir, "甲001-1~2 診断書.pdf")) as out:
        assert out.page_count == 2
        assert _script_marks(out) == []
        assert all(pg.first_annot is not None for pg in out)


@pytest.mark.parametrize("cell", ["甲1-1~2", "甲００１－１～２", "甲第１号証の１～２", "甲001ｰ1〜2", "甲001‐1∼2"])
def test_branch_bundle_full_width_marks(branch_dir, cell):
    """全角の数字・ハイフン・「～」で書いた範囲も、手引の半角「甲001-1~2」として結合する。"""
    plans = rename.build_plan(str(branch_dir), RI.parse_pasted(f"{cell}\t診断書\n"))
    assert plans[0].status == rename.STATUS_MERGE
    assert plans[0].new_name == "甲001-1~2 診断書.pdf"


def test_schedule_merged_row_merges_in_rename(branch_dir, tmp_path):
    """証拠説明書で枝番をまとめた行は、ファイル名変換で1つのPDFに結合する。個別の行は結合しない。"""
    from ltl_prep.core import schedule as sc
    items = sc.collect_items(str(branch_dir))
    merged, _ = sc.merge_branches([it for it in items if it.evidence_number.startswith("甲001-")])
    merged.title = "診断書"
    x = tmp_path / "説明書.xlsx"
    x.write_bytes(sc.build_schedule_xlsx([merged]))
    plans = rename.build_plan(str(branch_dir), RI.read_records(str(x)))
    assert [(p.status, p.new_name) for p in plans if p.status == rename.STATUS_MERGE] == \
        [(rename.STATUS_MERGE, "甲001-1~2 診断書.pdf")]


def test_one_item_range_then_same_number_uses_the_same_pdf(tmp_path):
    """1件だけの範囲（甲1-1~1）と同じ番号の行は、元のPDFが同じなので「衝突」にしない（整理の前と同じ）。"""
    pymupdf.open().new_page().parent.save(str(tmp_path / "甲001-1.pdf"))
    plans = rename.build_plan(str(tmp_path), [("甲1-1~1", "写真"), ("甲1-1", "写真")])
    assert [p.status for p in plans] == [rename.STATUS_MERGE, rename.STATUS_RENAME]
