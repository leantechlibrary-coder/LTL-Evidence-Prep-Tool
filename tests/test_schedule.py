import json
import io

import openpyxl
import pymupdf
import pytest

from ltl_prep.core import schedule as sc
from ltl_prep.core.dates import to_wareki

from conftest import make_pdf


# ---- 和暦 ----

@pytest.mark.parametrize("src, expected", [
    ("2024年3月15日", "R6.3.15"),
    ("2019年5月1日", "R1.5.1"),
    ("2019年4月30日", "H31.4.30"),
    ("1989年1月8日", "H1.1.8"),
    ("1989年1月7日", "S64.1.7"),
    ("1926年12月24日", "1926年12月24日"),   # 昭和より前はそのまま
    ("2024年2月30日", "2024年2月30日"),     # 存在しない日付はそのまま
    ("令和6年3月15日", "令和6年3月15日"),   # 読めない形式はそのまま
    ("", ""),
])
def test_to_wareki(src, expected):
    assert to_wareki(src) == expected


# ---- 号証の収集 ----

def test_collect_items_sorts_and_flags_unreadable(tmp_path):
    for nm in ("乙A001 契約書.pdf", "甲010.pdf", "甲002-2.pdf", "甲002-1.pdf", "スキャン.pdf", "甲003-1~2 束.pdf"):
        make_pdf(tmp_path / nm)
    (tmp_path / "メモ.txt").write_text("x")
    items = sc.collect_items(str(tmp_path))
    assert [it.evidence_number for it in items] == ["甲002-1", "甲002-2", "甲003-1~2", "甲010", "乙A001", ""]
    assert items[-1].remark == "号証を読めません"


# ---- 画像 ----

def test_render_first_page_png(tmp_path):
    p = tmp_path / "a.pdf"
    make_pdf(p, pages=2)
    png = sc.render_first_page_png(str(p))
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


def test_render_caps_huge_pages(tmp_path):
    p = tmp_path / "big.pdf"
    doc = pymupdf.open()
    doc.new_page(width=5000, height=5000)
    doc.save(str(p))
    doc.close()
    png = sc.render_first_page_png(str(p))
    pix = pymupdf.Pixmap(png)
    assert max(pix.width, pix.height) <= sc.MAX_IMAGE_SIDE


def test_render_rejects_encrypted(tmp_path):
    p = tmp_path / "enc.pdf"
    doc = pymupdf.open()
    doc.new_page()
    doc.save(str(p), encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="u")
    doc.close()
    with pytest.raises(ValueError):
        sc.render_first_page_png(str(p))


# ---- 返答の検証 ----

def test_validate_extraction_accepts_json_and_fence():
    raw = '```json\n{"title":"請求書","author":"株式会社A","date":"2024年3月15日","purpose":"請求金額の存在","extra":1}\n```'
    assert sc.validate_extraction(raw) == {
        "title": "請求書", "author": "株式会社A", "date": "2024年3月15日", "purpose": "請求金額の存在",
        "addressee": "", "amount": "", "kind": "",
    }


def test_validate_extraction_fills_missing_and_cleans():
    out = sc.validate_extraction({"title": "契約\n書\x00", "author": None})
    assert out == {"title": "契約 書", "author": "", "date": "", "purpose": "", "addressee": "", "amount": "",
                   "kind": ""}


@pytest.mark.parametrize("raw", [
    "これはJSONではありません",
    "[1,2]",
    json.dumps({"title": 123}),
    json.dumps({"title": "あ" * 101}),
    json.dumps({"purpose": ["配列"]}),
])
def test_validate_extraction_rejects(raw):
    with pytest.raises(sc.ExtractionError):
        sc.validate_extraction(raw)


# ---- xlsx ----

def test_write_schedule_xlsx(tmp_path):
    items = [
        sc.EvidenceItem(path="C:/秘密の依頼者/甲001.pdf", evidence_number="甲001", title="=HYPERLINK(\"http://x\")",
                        date="R6.3.15", author="株式会社A", purpose="契約の成立"),
        sc.EvidenceItem(path="x", evidence_number="", remark="号証を読めません"),
    ]
    dest = sc.write_schedule_xlsx(items, tmp_path)
    wb = openpyxl.load_workbook(dest)
    ws = wb.active
    assert ws["A11"].value == "号証"
    assert ws["A12"].value == "甲001" and ws["C12"].value == "R6.3.15" and ws["E12"].value == "契約の成立"
    assert ws["B12"].data_type == "s" and ws["B12"].value.startswith("=")   # 数式にならない
    assert ws["G13"].value == "号証を読めません"
    # 保存場所（PC内のフォルダ名）が書類に残らない
    for row in ws.iter_rows(values_only=True):
        assert not any(isinstance(v, str) and "秘密の依頼者" in v for v in row)
    with pytest.raises(Exception):
        sc.write_schedule_xlsx(items, tmp_path)   # 上書きしない


def test_duplicate_kosho_marked_and_blocked(tmp_path):
    """同じ号証のPDFが2つあれば備考で知らせ、書き出し前の確認で止める（レビュー H3）。"""
    import pymupdf
    from ltl_prep.core import schedule as S
    for name in ("甲001.pdf", "甲第1号証.pdf", "甲002.pdf"):
        doc = pymupdf.open(); doc.new_page(); doc.save(str(tmp_path / name)); doc.close()
    items = S.collect_items(str(tmp_path))
    assert [it.remark for it in items].count(S.DUPLICATE_REMARK) == 2
    problems = S.check_items(items)
    assert len(problems) == 1 and "2行目" in problems[0] and "1行目" in problems[0]


def test_control_chars_cleaned_and_long_cell_named(tmp_path):
    """制御文字は取り除いて書き出せる。長すぎる欄は行と欄を名指しする（レビュー M4）。"""
    from ltl_prep.core import schedule as S
    assert S.clean_text("契約書\x0b写し\n2通") == "契約書写し 2通"
    it = S.EvidenceItem(path="a.pdf", evidence_number="甲001", title="契約書\x0b写し")
    data = S.build_schedule_xlsx([it])
    assert data[:2] == b"PK"
    long = S.EvidenceItem(path="b.pdf", evidence_number="甲002", purpose="あ" * (S.CELL_MAX + 1))
    problems = S.check_items([it, long])
    assert problems == [f"2行目（甲002）の立証趣旨が長すぎます（{S.CELL_MAX}文字まで）。"]


def test_form_goes_after_title_in_new_style():
    """原本・写しを選んだ行だけ標目に続けて書く。選ばない行は電磁的記録（A10の注記）。"""
    import io
    import openpyxl
    from ltl_prep.core import schedule as S
    items = [S.EvidenceItem(path="a.pdf", evidence_number="甲001", title="売買契約書", form="原本"),
             S.EvidenceItem(path="b.pdf", evidence_number="甲002", title="領収書")]
    ws = openpyxl.load_workbook(io.BytesIO(S.build_schedule_xlsx(items))).active
    assert ws["B12"].value == "売買契約書 原本" and ws["B13"].value == "領収書"
    assert "電磁的記録" in ws["A10"].value


def test_old_style_has_form_column_and_no_note():
    import io
    import openpyxl
    from ltl_prep.core import schedule as S
    items = [S.EvidenceItem(path="a.pdf", evidence_number="甲001", title="売買契約書", form="写し",
                            date="R6.3.15", author="株式会社山田商事", purpose="売買契約の成立", remark="紙を電子化")]
    ws = openpyxl.load_workbook(io.BytesIO(S.build_schedule_xlsx(items, old_style=True))).active
    assert ws["A10"].value is None
    assert [ws.cell(12, c).value for c in range(1, 8)] == \
        ["甲001", "売買契約書", "写し", "R6.3.15", "株式会社山田商事", "売買契約の成立", None]
    assert "写しの別" in ws["C11"].value


# ---- 枝番の行をまとめる・分ける ----

def _branch_items():
    return [sc.EvidenceItem(path=f"/x/甲003-{b}.pdf", evidence_number=f"甲003-{b}", title="領収書",
                            date=d, author="株式会社A", purpose="代金を支払った事実", remark=rm)
            for b, d, rm in ((1, "R6.3.1", ""), (2, "R6.4.1", "紙を電子化"), (3, "2024年5月31日", "紙を電子化"))]


def test_merge_branches_writes_one_row():
    items = _branch_items()
    merged, differ = sc.merge_branches(list(reversed(items)))   # 選んだ順に関係なく枝番順
    assert merged.evidence_number == "甲003-1~3"
    assert merged.path == "/x/甲003-1.pdf" and merged.paths == [it.path for it in items]
    assert (merged.title, merged.author, merged.purpose) == ("領収書", "株式会社A", "代金を支払った事実")
    assert merged.date == "R6.3.1～R6.5.31" and merged.remark == "紙を電子化"
    assert differ == {"date"}
    assert sc.split_branches(merged) == items


def test_merge_branches_takes_first_when_titles_differ():
    items = _branch_items()[:2]
    items[1].title = "請求書"
    merged, differ = sc.merge_branches(items)
    assert merged.evidence_number == "甲003-1~2" and merged.title == "領収書"
    assert "title" in differ


@pytest.mark.parametrize("numbers, word", [
    (["甲003-1"], "2つ以上"),
    (["甲003-1", "甲004-1"], "同じ番号"),
    (["甲003-1", "甲003-3"], "続いた枝番"),
    (["甲003", "甲003-1"], "枝番がありません"),
    (["甲003-1", "甲003-1"], "重なって"),
    (["甲003-1", "乙003-2"], "同じ番号"),
])
def test_merge_error(numbers, word):
    items = [sc.EvidenceItem(path=f"/x/{i}.pdf", evidence_number=n) for i, n in enumerate(numbers)]
    assert word in sc.merge_error(items)
    with pytest.raises(ValueError):
        sc.merge_branches(items)


def test_merged_row_cannot_be_merged_again():
    merged, _ = sc.merge_branches(_branch_items()[:2])
    other = sc.EvidenceItem(path="/x/c.pdf", evidence_number="甲003-3")
    assert "さらに" in sc.merge_error([merged, other])


def test_xlsx_writes_merged_row_once(tmp_path):
    merged, _ = sc.merge_branches(_branch_items())
    ws = openpyxl.load_workbook(io.BytesIO(sc.build_schedule_xlsx([merged]))).active
    assert ws["A12"].value == "甲003-1~3" and ws["A13"].value is None


@pytest.mark.parametrize("title, form, expected", [
    ("売買契約書", "原本", "売買契約書 原本"),
    ("売買契約書", "写し", "売買契約書 写し"),
    ("売買契約書原本", "原本", "売買契約書 原本"),     # 手で付けてあっても二重にしない
    ("売買契約書　 原本", "原本", "売買契約書 原本"),
    ("売買契約書", "", "売買契約書"),
    ("", "写し", "写し"),
])
def test_title_with_form_puts_half_width_space(title, form, expected):
    assert sc.title_with_form(title, form) == expected


@pytest.mark.parametrize("remark, form, expected", [
    ("紙を電子化", "原本", ""),
    ("紙を電子化、R6.3頃作成", "写し", "R6.3頃作成"),
    ("同じ号証のPDFが複数あります（要確認）、紙を電子化", "原本", "同じ号証のPDFが複数あります（要確認）"),
    ("紙を電子化", "", "紙を電子化"),           # 電磁的記録で出す行はそのまま
])
def test_remark_drops_paper_scan_for_original_or_copy(remark, form, expected):
    assert sc.remark_for_form(remark, form) == expected


def test_xlsx_new_style_drops_paper_scan_when_form_chosen():
    items = [sc.EvidenceItem(path="a.pdf", evidence_number="甲001", title="契約書", form="原本", remark="紙を電子化"),
             sc.EvidenceItem(path="b.pdf", evidence_number="甲002", title="領収書", remark="紙を電子化")]
    ws = openpyxl.load_workbook(io.BytesIO(sc.build_schedule_xlsx(items))).active
    assert ws["G12"].value is None and ws["G13"].value == "紙を電子化"
