import pymupdf
import pytest

from ltl_prep.core import split_hints as sh
from ltl_prep.core.split_hints import PageFeatures as F


def _doc(path, pages):
    """pages: 各ページの [(y, 文字, 大きさ, x)] の並び。None は白紙。"""
    doc = pymupdf.open()
    for spec in pages:
        if isinstance(spec, tuple) and spec and spec[0] == "size":
            doc.new_page(width=spec[1], height=spec[2])
            continue
        page = doc.new_page(width=595, height=842)
        for y, text, size, *x in spec or ():
            page.insert_text((x[0] if x else 72, y), text, fontsize=size, fontname="japan")
    doc.save(str(path))
    doc.close()


BODY = [(300, "本文の行です。これは証拠の本文として書かれています。", 10),
        (320, "二行目の本文です。特に意味はありません。", 10)]


@pytest.mark.parametrize("line, expected", [
    ("1/3", (1, 3)), ("２ / ３", (2, 3)), ("- 1 -", (1, None)), ("3頁", (3, None)),
    ("3ページ中1ページ", (1, 3)), ("全3頁中2頁", (2, 3)), ("1 of 4", (1, 4)), ("(2)", (2, None)), ("p.5", (5, None)),
    ("4/3", None), ("令和6年4月1日", None), ("123456789/2", None),
])
def test_parse_page_number(line, expected):
    assert sh.parse_page_number(line) == expected


@pytest.mark.parametrize("line, ok", [
    ("甲第1号証", True), ("甲１", True), ("乙A第12号証の2", True), ("甲第1号証の写し", False), ("甲野太郎", False),
])
def test_is_stamp_text(line, ok):
    assert sh.is_stamp_text(line) is ok


def test_title_word_only_on_short_lines():
    assert sh.find_title_word("金 銭 消 費 貸 借 契 約 書") == "契約書"
    assert sh.find_title_word("本件契約書の第3条に基づき、甲は乙に対して以下のとおり支払う。") == ""


def test_score_page_number_reset_is_high():
    pages = [F(has_text=True, page_number=(1, 2)), F(has_text=True, page_number=(2, 2)),
             F(has_text=True, page_number=(1, 1))]
    cands = sh.score_pages(pages)
    assert [c.page for c in cands] == [2]
    assert "ページ番号が1に戻る" in cands[0].reasons


def test_score_after_last_page():
    pages = [F(has_text=True, page_number=(2, 2)), F(has_text=True, title="領収書")]
    (c,) = sh.score_pages(pages)
    assert c.level == sh.HIGH and "前のページが最後のページ（2/2）" in c.reasons


def test_score_continuing_page_number_suppresses_title():
    pages = [F(has_text=True, page_number=(1, 3)), F(has_text=True, page_number=(2, 3), date_at_top=True)]
    assert sh.score_pages(pages) == []


def test_score_stamp_and_title_high():
    pages = [F(has_text=True), F(has_text=True, stamp=True, title="契約書")]
    (c,) = sh.score_pages(pages)
    assert c.level == sh.HIGH and c.score == 1.0


def test_score_image_only_blank_and_size_change():
    pages = [F(), F(blank=True), F(), F(width=842, height=595), F(width=842, height=595)]
    by = {c.page: c for c in sh.score_pages(pages)}
    assert set(by) == {2, 3}
    assert "前のページが白紙" in by[2].reasons
    assert "用紙の向きが変わる" in by[3].reasons
    assert 1 not in by   # 白紙そのものは先頭にしない


def test_many_blanks_weaken_blank_cue():
    # 両面スキャンの裏面（1枚おきに白紙）では白紙の重みを下げる
    pages = [F(), F(blank=True)] * 4
    assert all(c.level == sh.LOW for c in sh.score_pages(pages))


def test_estimate_on_pdf(tmp_path):
    src = tmp_path / "束.pdf"
    _doc(src, [
        [(80, "金銭消費貸借契約書", 20), *BODY, (820, "1/2", 9, 290)],
        [*BODY, (500, "以上", 10), (820, "2/2", 9, 290)],
        [(60, "甲第2号証", 14, 450), (100, "領収書", 20), *BODY],
        None,
        [(60, "件名：ご連絡", 10), (80, "差出人：山田", 10), *BODY],
        [*BODY],
    ])
    before = src.read_bytes()
    est = sh.estimate_split_points(str(src))
    by = est.by_page()
    assert est.page_count == 6
    assert 1 not in by                       # ページ番号の続き
    assert by[2].level == sh.HIGH            # 号証の印＋表題＋前ページの「以上」
    assert "号証の印がある" in by[2].reasons
    assert 3 not in by                       # 白紙そのもの
    assert 4 in by and "メールの見出しがある" in by[4].reasons
    assert 5 not in by                       # 本文だけのページ
    assert est.image_only_pages == [3]
    assert src.read_bytes() == before


def test_estimate_rotated_page_uses_visual_top(tmp_path):
    src = tmp_path / "rot.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 300), "本文だけのページです。本文だけのページです。", fontname="japan")
    p = doc.new_page(width=595, height=842)
    # 90度回したページの「見た目の上端」は、元の座標では左端になる
    p.insert_text((40, 700), "請求書", fontsize=20, fontname="japan", rotate=90)
    p.insert_text((300, 700), "本文の行です。本文の行です。本文の行です。", fontname="japan", rotate=90)
    p.set_rotation(90)
    doc.save(str(src))
    doc.close()
    by = sh.estimate_split_points(str(src)).by_page()
    assert 1 in by and any("請求書" in r for r in by[1].reasons)


def test_estimate_stop_and_errors(tmp_path):
    src = tmp_path / "a.pdf"
    _doc(src, [BODY] * 3)
    est = sh.estimate_split_points(str(src), should_stop=lambda: True)
    assert est.truncated and est.candidates == []
    with pytest.raises(ValueError):
        sh.estimate_split_points(str(tmp_path / "none.pdf"))
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    with pytest.raises(ValueError):
        sh.estimate_split_points(str(bad))


def test_progress_reported(tmp_path):
    src = tmp_path / "a.pdf"
    _doc(src, [BODY] * 3)
    seen = []
    sh.estimate_split_points(str(src), progress=lambda d, t: seen.append((d, t)))
    assert seen[-1] == (3, 3)
