import openpyxl
import pymupdf
import pytest

from ltl_prep.core import order_hints as oh
from ltl_prep.core.kosho import Kosho


def _pdf(path, lines):
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    for i, t in enumerate(lines):
        p.insert_text((72, 80 + i * 24), t, fontsize=12, fontname="japan")
    doc.save(str(path))
    doc.close()


def _xlsx(path, rows, header=("号証", "標　目", "作成\n年月日", "作成者", "立証趣旨")):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["証拠説明書"])
    ws.append(list(header))
    for r in rows:
        ws.append(list(r))
    wb.save(str(path))


@pytest.mark.parametrize("text, ymd", [
    ("令和6年4月1日", (2024, 4, 1)), ("R6.4.1", (2024, 4, 1)), ("平成元年1月8日", (1989, 1, 8)),
    ("２０２３年１２月３日", (2023, 12, 3)), ("2024-04-01 00:00:00", (2024, 4, 1)),
    ("不明", None), ("令和6年13月1日", None),
])
def test_parse_date(text, ymd):
    assert oh.parse_date(text) == ymd


def test_clean_title_drops_copy_words():
    assert oh.clean_title("金銭消費貸借契約書（写し）") == "金銭消費貸借契約書"
    assert oh.clean_title("領収書 原本") == "領収書"


def test_rows_from_grid_reads_columns_and_skips_ranges():
    grid = [["号証", "標目", "作成年月日", "作成者"],
            ["甲1", "契約書", "令和6年4月1日", "山田太郎"],
            ["甲2の1", "領収書", "", ""],
            ["甲3-1~5", "写真", "", ""],     # 範囲表記は読まない
            ["", "", "", ""],
            ["甲1", "重複", "", ""]]
    rows, skipped = oh.rows_from_grid(grid)
    assert [r.label for r in rows] == ["甲第1号証", "甲第2号証の1"]
    assert rows[0].date == (2024, 4, 1) and rows[0].author == "山田太郎"
    assert skipped == 2
    with pytest.raises(ValueError, match="見出し"):
        oh.rows_from_grid([["a", "b"]])


def _row(i, n, title, date=None, author="", branch=None, sei="甲"):
    return oh.ScheduleRow(index=i, kosho=Kosho(sei, n, branch=branch), title=title, date=date, author=author)


def test_match_by_text_and_confidence():
    rows = [_row(0, 1, "金銭消費貸借契約書", (2024, 4, 1), "山田太郎"),
            _row(1, 2, "領収書"),
            _row(2, 3, "内容証明郵便（写し）")]
    files = [("/x/束_001.pdf", "通知書\n内容証明郵便\n令和6年5月1日"),
             ("/x/束_002.pdf", "金銭消費貸借契約書\n貸主 山田太郎\n令和6年4月1日"),
             ("/x/束_003.pdf", "領収書\n金10万円"),
             ("/x/束_004.pdf", "写真")]
    est = oh.match(rows, files)
    assert [h.path for h in est.hints] == ["/x/束_002.pdf", "/x/束_003.pdf", "/x/束_001.pdf", "/x/束_004.pdf"]
    first = est.hints[0]
    assert first.row.index == 0 and first.level == oh.HIGH
    assert "作成日が一致" in first.reasons
    assert est.hints[-1].row is None and est.hints[-1].level == oh.NONE
    assert est.missing_rows == []


def test_filename_or_stamp_number_is_decisive():
    rows = [_row(0, 1, "契約書"), _row(1, 2, "契約書")]
    est = oh.match(rows, [("/x/甲002.pdf", "契約書"), ("/x/scan.pdf", "甲第1号証\n契約書")])
    assert [(h.path, h.level) for h in est.hints] == [("/x/scan.pdf", oh.HIGH), ("/x/甲002.pdf", oh.HIGH)]


def test_ambiguous_titles_are_low():
    rows = [_row(0, 1, "領収書"), _row(1, 2, "領収書")]
    est = oh.match(rows, [("/x/a.pdf", "領収書"), ("/x/b.pdf", "領収書")])
    assert all(h.level == oh.LOW for h in est.hints)


def test_plan_from_estimate_branches_and_gaps():
    hints = [oh.OrderHint("/a", _row(0, 3, "a"), 1, oh.HIGH),
             oh.OrderHint("/b", _row(1, 4, "b", branch=1), 1, oh.HIGH),
             oh.OrderHint("/c", _row(2, 4, "c", branch=2), 1, oh.HIGH),
             oh.OrderHint("/d", _row(3, 6, "d"), 1, oh.HIGH),
             oh.OrderHint("/e", None, 0, oh.NONE)]
    plan = oh.plan_from_estimate(oh.OrderEstimate(hints=hints))
    assert plan.prefix == "甲" and plan.start == 3
    assert [e["branch"] for e in plan.entries] == [False, False, True, False, False]
    assert any("甲第6号証の前で番号が飛んで" in w for w in plan.warnings)
    assert any("1件" in w for w in plan.warnings)
    from ltl_prep.core import stamp
    nums = stamp.number_in_order([e["branch"] for e in plan.entries], plan.start)
    assert nums[:3] == [(3, 0), (4, 1), (4, 2)]


def test_plan_prefix_with_kigou():
    hints = [oh.OrderHint("/a", oh.ScheduleRow(0, Kosho("乙", 1, kigou="A"), "a"), 1, oh.HIGH)]
    assert oh.plan_from_estimate(oh.OrderEstimate(hints=hints)).prefix == "乙A"


def test_estimate_order_end_to_end(tmp_path):
    sched = tmp_path / "証拠説明書.xlsx"
    _xlsx(sched, [("甲1", "請求書", "令和6年4月1日", "株式会社A", "x"),
                  ("甲2", "領収書（写し）", "令和6年4月10日", "株式会社B", "y")])
    a, b = tmp_path / "束_001.pdf", tmp_path / "束_002.pdf"
    _pdf(a, ["領収書", "令和6年4月10日", "株式会社B"])
    _pdf(b, ["請求書", "令和6年4月1日", "株式会社A"])
    before = (sched.read_bytes(), a.read_bytes(), b.read_bytes())
    seen = []
    est = oh.estimate_order(str(sched), [str(a), str(b)], progress=lambda d, t: seen.append((d, t)))
    assert [h.path for h in est.hints] == [str(b), str(a)]
    assert all(h.level == oh.HIGH for h in est.hints)
    assert seen[-1] == (2, 2)
    assert (sched.read_bytes(), a.read_bytes(), b.read_bytes()) == before


def test_estimate_order_image_only_pdf_has_no_text(tmp_path):
    sched = tmp_path / "s.csv"
    sched.write_text("号証,標目\n甲1,請求書\n", encoding="utf-8")
    img = tmp_path / "img.pdf"
    doc = pymupdf.open()
    doc.new_page()
    doc.save(str(img))
    doc.close()
    est = oh.estimate_order(str(sched), [str(img)])
    assert est.hints[0].row is None and [r.label for r in est.missing_rows] == ["甲第1号証"]
