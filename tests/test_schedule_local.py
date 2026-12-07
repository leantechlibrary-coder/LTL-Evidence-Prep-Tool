"""証拠説明書の下書き（AIなし・PCの中だけ）。OCR を使う試験はモデルがないとき飛ばす。"""
import hashlib
from pathlib import Path

import pymupdf
import pytest

from ltl_prep.core import ocr
from ltl_prep.core import schedule_local as sl

needs_models = pytest.mark.skipif(not ocr.available(), reason="OCRのモデルがありません")

BODY = "本文の行です。ここには証拠の中身が書かれています。"


def _pdf(path, lines, image_only=False):
    doc = pymupdf.open()
    p = doc.new_page()
    for (x, y), text, size in lines:
        p.insert_text((x, y), text, fontsize=size, fontname="japan")
    if image_only:
        pix = p.get_pixmap(dpi=200)
        doc = pymupdf.open()
        q = doc.new_page()
        q.insert_image(q.rect, pixmap=pix)
    doc.save(str(path))
    return str(path)


LETTER = [((400, 70), "令和6年3月15日", 11), ((72, 100), "株式会社東西物産 御中", 12),
          ((380, 130), "株式会社山田商事", 11), ((380, 148), "代表取締役 鈴木一郎", 11),
          ((250, 200), "通知書", 18), *[((72, 240 + 16 * k), BODY, 10) for k in range(5)],
          ((500, 40), "甲第3号証", 12)]


def test_letter_text_layer(tmp_path):
    d = sl.draft_pdf(_pdf(tmp_path / "a.pdf", LETTER), use_ocr=False)
    assert (d.title, d.date, d.author, d.purpose) == ("通知書", "2024年3月15日", "株式会社山田商事", "通知の事実")
    assert {"title", "date", "author", "purpose"} <= d.sure
    assert not d.by_ocr


def test_addressee_and_stamp_are_not_taken(tmp_path):
    lines = [((72, 100), "株式会社東西物産 御中", 12), ((250, 200), "ご案内", 18),
             *[((72, 240 + 16 * k), BODY, 10) for k in range(3)], ((500, 40), "甲第12号証", 14)]
    d = sl.draft_pdf(_pdf(tmp_path / "a.pdf", lines), use_ocr=False)
    assert d.title == "ご案内"
    assert d.author == ""      # 宛名しかない → 空のまま
    assert d.date == ""


def test_contract_parties_both_become_author(tmp_path):
    lines = [((200, 80), "業務委託契約書", 18), *[((72, 140 + 18 * k), BODY, 10) for k in range(8)],
             ((72, 360), "2024年4月1日", 11), ((300, 390), "甲 株式会社山田商事", 11),
             ((300, 420), "乙 合同会社みなと企画", 11)]
    d = sl.draft_pdf(_pdf(tmp_path / "a.pdf", lines), use_ocr=False)
    assert d.title == "業務委託契約書"
    assert d.author == "株式会社山田商事・合同会社みなと企画"
    assert "author" not in d.sure
    assert d.purpose == "業務委託契約の成立"


def test_mail_from_line(tmp_path):
    lines = [((72, 70), "件名：ご連絡", 11), ((72, 88), "差出人：さくら法律事務所 田中花子 <info@example.jp>", 11),
             ((72, 106), "宛先：株式会社東西物産", 11), ((72, 124), "日時：2024/12/2 10:15", 11)]
    d = sl.draft_pdf(_pdf(tmp_path / "a.pdf", lines), use_ocr=False)
    assert d.author == "さくら法律事務所田中花子"   # 日本語の間の空白は詰める
    assert d.date == "2024年12月2日"     # 時刻の 10 を日にくっつけない
    assert d.title == ""                 # 表題がなければ空


def test_person_author_is_left_empty(tmp_path):
    lines = [((250, 80), "陳述書", 20), ((400, 110), "令和6年5月1日", 11), ((400, 130), "鈴木一郎", 11)]
    d = sl.draft_pdf(_pdf(tmp_path / "a.pdf", lines), use_ocr=False)
    assert d.title == "陳述書" and d.date == "2024年5月1日"
    assert d.author == ""   # 個人名は会社名のように見分けられない。あてずっぽうで埋めない


def test_image_only_without_ocr_is_empty(tmp_path):
    d = sl.draft_pdf(_pdf(tmp_path / "a.pdf", LETTER, image_only=True), use_ocr=False)
    assert d.fields() == {"title": "", "date": "", "author": "", "purpose": ""}


def test_source_pdf_is_not_changed(tmp_path):
    path = _pdf(tmp_path / "a.pdf", LETTER)
    before = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    sl.draft_pdf(path, use_ocr=False)
    assert hashlib.sha256(Path(path).read_bytes()).hexdigest() == before


def test_draft_many_keeps_going(tmp_path):
    good = _pdf(tmp_path / "a.pdf", LETTER)
    bad = tmp_path / "b.pdf"
    bad.write_bytes(b"not a pdf")
    seen = []
    res = sl.draft_many([good, str(bad)], progress=lambda i, n: seen.append((i, n)))
    assert res[0].draft and res[0].draft.title == "通知書"
    assert res[1].draft is None and res[1].error
    assert seen[-1] == (2, 2)


def test_draft_many_stops():
    assert sl.draft_many(["x.pdf"], should_stop=lambda: True) == []


def test_ocr_text_cleanup():
    assert sl._ocr_text("令和6年1 2月16日") == "令和6年12月16日"
    assert sl._ocr_text("発行日2 0 2 4 / 3 / 2 2") == "発行日2024/3/22"
    assert sl._ocr_text("2024/12/2 10:15") == "2024/12/2 10:15"
    assert sl._ocr_text("鈴木—郎") == "鈴木一郎"


def test_join_boxes_on_one_row():
    out = sl._join_boxes([("青葉クリニック", 437, 309, 517, 323), ("医療法人社団青葉会", 329, 309, 443, 322)])
    assert [o[0] for o in out] == ["医療法人社団青葉会 青葉クリニック"]
    apart = sl._join_boxes([("左", 72, 100, 90, 112), ("右", 400, 100, 420, 112)])
    assert len(apart) == 2


@needs_models
def test_letter_image_only_by_ocr(tmp_path):
    d = sl.draft_pdf(_pdf(tmp_path / "a.pdf", LETTER, image_only=True), use_ocr=True)
    assert d.by_ocr
    assert d.title == "通知書"
    assert d.date == "2024年3月15日"
    assert d.author == "株式会社山田商事"
    assert d.sure == set()     # OCR で読んだ欄は全部、人に確かめてもらう
