"""証拠説明書の下書き（AIなし・PCの中だけ）。OCR を使う試験はモデルがないとき飛ばす。"""
import hashlib
from pathlib import Path

import pymupdf
import pytest

from ltl_prep.core import dates, ocr, page_lines
from ltl_prep.core import schedule_local as sl
from ltl_prep.core.ocr_text import fix_confusions, ocr_text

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
    assert (d.title, d.date, d.author) == ("通知書", "2024年3月15日", "株式会社山田商事")
    assert d.purpose == "株式会社山田商事が株式会社東西物産に対し令和6年3月15日付けで通知書を送付した事実"
    assert {"title", "date", "author"} <= d.sure
    assert "purpose" not in d.sure       # ひな形に差し込んだ文は人に確かめてもらう
    assert d.remark == ""                # 文字で作ったPDFは「紙を電子化」を入れない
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
    assert d.purpose == "株式会社山田商事と合同会社みなと企画が令和6年4月1日、業務委託契約を締結した事実"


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
    assert d.fields() == {"title": "", "date": "", "author": "", "purpose": "", "remark": "紙を電子化"}
    assert d.scanned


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
    assert ocr_text("令和6年1 2月16日") == "令和6年12月16日"
    assert ocr_text("発行日2 0 2 4 / 3 / 2 2") == "発行日2024/3/22"
    assert ocr_text("2024/12/2 10:15") == "2024/12/2 10:15"
    assert ocr_text("鈴木—郎") == "鈴木一郎"


def test_join_boxes_on_one_row():
    out = page_lines._join_boxes([("青葉クリニック", 437, 309, 517, 323), ("医療法人社団青葉会", 329, 309, 443, 322)])
    assert [o[0] for o in out] == ["医療法人社団青葉会 青葉クリニック"]
    apart = page_lines._join_boxes([("左", 72, 100, 90, 112), ("右", 400, 100, 420, 112)])
    assert len(apart) == 2


@needs_models
def test_letter_image_only_by_ocr(tmp_path):
    d = sl.draft_pdf(_pdf(tmp_path / "a.pdf", LETTER, image_only=True), use_ocr=True)
    assert d.by_ocr
    assert d.title == "通知書"
    assert d.date == "2024年3月15日"
    assert d.author == "株式会社山田商事"
    assert d.sure == set()     # OCR で読んだ欄は全部、人に確かめてもらう


# --- 日付（漢数字・役割・頃作成） ---------------------------------------------------

@pytest.mark.parametrize("text,want", [
    ("令和六年三月十五日", (2024, 3, 15)),
    ("平成三十一年四月三十日", (2019, 4, 30)),
    ("令和元年五月一日", (2019, 5, 1)),
    ("二〇二四年十二月一日", (2024, 12, 1)),
])
def test_kanji_dates(text, want):
    assert [(f.y, f.m, f.d) for f in dates.find_dates(text)] == [want]


def test_kanji_article_is_not_a_date():
    assert dates.find_dates("第三十一条") == []


def test_invalid_dates_are_dropped():
    import datetime as dt
    today = dt.date(2026, 12, 8)
    assert dates.find_dates("令和6年2月30日", today) == []          # ない日付
    assert dates.find_dates("令和元年4月1日", today) == []           # 令和の前
    assert dates.find_dates("2030年1月1日", today) == []             # 今日より後


def test_month_only_date_becomes_remark():
    lines = [sl.Line("契約書", 0.4, 0.1, 0.6, 0.13, 18), sl.Line("令和6年3月吉日", 0.6, 0.2, 0.9, 0.22, 11)]
    date, sure, note = sl.guess_date(lines)
    assert date == "2024年3月1日" and not sure and note == "R6.3頃作成"


def test_payment_deadline_is_not_the_date():
    lines = [sl.Line("お支払期限 令和6年3月31日", 0.6, 0.1, 0.9, 0.12, 10),
             sl.Line("発行日 令和6年3月1日", 0.6, 0.13, 0.9, 0.15, 10)]
    assert sl.guess_date(lines)[:2] == ("2024年3月1日", True)


def test_birthday_only_gives_no_date():
    lines = [sl.Line("生年月日 昭和50年1月2日", 0.1, 0.3, 0.5, 0.32, 10)]
    assert sl.guess_date(lines)[0] == ""


# --- 金額・宛名・種類・立証趣旨 -----------------------------------------------------

def test_receipt_purpose_template(tmp_path):
    lines = [((250, 80), "領収書", 20), ((72, 130), "株式会社青葉物産 様", 12),
             ((72, 170), "金3,000,000円", 14), ((72, 215), "上記正に領収いたしました。", 11),
             ((380, 260), "令和6年3月15日", 11), ((380, 280), "株式会社山田商事", 11)]
    d = sl.draft_pdf(_pdf(tmp_path / "a.pdf", lines), use_ocr=False)
    assert (d.kind, d.amount, d.addressee) == ("領収書", "300万円", "株式会社青葉物産")
    assert d.purpose == "株式会社山田商事が株式会社青葉物産から300万円を受領した事実"


def test_purpose_falls_back_when_values_missing():
    assert sl.build_purpose("領収書", "領収書", "", "", "300万円", "") == ("支払の事実", True)


def test_kind_from_body_when_title_missing():
    lines = [sl.Line("下記のとおりご請求申し上げます。", 0.1, 0.3, 0.8, 0.32, 10)]
    assert sl.guess_kind(lines, "") == "請求書"


def test_amount_format():
    lines = [sl.Line("ご請求金額 ¥452,800", 0.1, 0.3, 0.8, 0.32, 10), sl.Line("内消費税 41,163円", 0.1, 0.4, 0.8, 0.42, 10)]
    assert sl.guess_amount(lines) == "452,800円"


# --- 作成者の取り方 -----------------------------------------------------------------

def test_statement_signer_name(tmp_path):
    lines = [((250, 80), "陳述書", 20), *[((72, 130 + 16 * k), BODY, 10) for k in range(20)],
             ((360, 600), "令和6年5月1日", 11), ((360, 620), "氏名 佐藤花子 印", 11)]
    d = sl.draft_pdf(_pdf(tmp_path / "a.pdf", lines), use_ocr=False)
    assert d.author == "佐藤花子" and "author" not in d.sure


def test_medical_certificate_author(tmp_path):
    lines = [((250, 80), "診断書", 20), ((72, 130), "氏名 佐藤花子", 11), ((72, 150), "傷病名 頸椎捻挫", 11),
             ((360, 300), "令和6年5月1日", 11), ((360, 320), "青葉クリニック", 11), ((360, 340), "医師 山本太郎", 11)]
    d = sl.draft_pdf(_pdf(tmp_path / "a.pdf", lines), use_ocr=False)
    assert d.author == "青葉クリニック山本太郎医師"


def test_last_page_gives_date_and_parties(tmp_path):
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((200, 80), "賃貸借契約書", fontsize=18, fontname="japan")
    for k in range(20):
        p.insert_text((72, 140 + 16 * k), BODY, fontsize=10, fontname="japan")
    q = doc.new_page()
    for (x, y), t in (((72, 500), "令和6年3月15日"), ((300, 530), "甲 株式会社山田商事"), ((300, 560), "乙 合同会社みなと企画")):
        q.insert_text((x, y), t, fontsize=11, fontname="japan")
    path = tmp_path / "a.pdf"
    doc.save(str(path))
    d = sl.draft_pdf(str(path), use_ocr=False)
    assert d.date == "2024年3月15日"
    assert d.author == "株式会社山田商事・合同会社みなと企画"
    assert d.purpose == "株式会社山田商事と合同会社みなと企画が令和6年3月15日、賃貸借契約を締結した事実"


def test_paper_remark_can_be_turned_off(tmp_path):
    d = sl.draft_pdf(_pdf(tmp_path / "a.pdf", LETTER, image_only=True), use_ocr=False, paper_remark=False)
    assert d.remark == ""


# --- 読み違いの補正 -----------------------------------------------------------------

@pytest.mark.parametrize("raw,want", [
    ("口ーン", "ローン"), ("サ一ビス", "サービス"), ("株式会杜山田", "株式会社山田"), ("合同金社みなと", "合同会社みなと"),
    ("工事", "工事"), ("人口", "人口"), ("山口", "山口"), ("2O24", "2024"), ("御中<ださい", "御中<ださい"),
    ("お<ださい", "おください"),
])
def test_fix_confusions(raw, want):
    assert fix_confusions(raw) == want


# --- スキャナの文字層・印影（OCR） ----------------------------------------------------

def _scanner_layer_pdf(path, lines, wrong):
    """画像の上に、わざと字を変えた見えない文字層を重ねたPDF（スキャナのOCR層のまね）。"""
    src = pymupdf.open(_pdf(path.with_name("src.pdf"), lines))
    pix = src[0].get_pixmap(dpi=200)
    doc = pymupdf.open()
    q = doc.new_page()
    q.insert_image(q.rect, pixmap=pix)
    for (x, y), text, size in lines:
        q.insert_text((x, y), wrong.get(text, text), fontsize=size, fontname="japan", render_mode=3)
    doc.save(str(path))
    return str(path)


def test_scanner_layer_is_detected(tmp_path):
    path = _scanner_layer_pdf(tmp_path / "a.pdf", LETTER, {"通知書": "通知害"})
    with pymupdf.open(path) as doc:
        assert page_lines.is_scanned_page(doc[0]) and page_lines.has_scanner_layer(doc[0])


@needs_models
def test_scanner_layer_is_checked_with_own_ocr(tmp_path):
    path = _scanner_layer_pdf(tmp_path / "a.pdf", LETTER, {"通知書": "通知害", "株式会社山田商事": "株式会杜山田商事"})
    d = sl.draft_pdf(path, use_ocr=True)
    assert d.title == "通知書"
    assert d.author == "株式会社山田商事"
    assert d.remark == "紙を電子化"
    assert d.sure == set()


def _ln(text, y0, size, x0=0.3, x1=0.7):
    return sl.Line(text, x0, y0, x1, y0 + 0.02, size)


_BODY = [_ln("本文の行です" + str(i), 0.5 + i * 0.03, 9.0, 0.1, 0.9) for i in range(8)]


def test_title_skips_greeting_and_prefers_largest():
    """タクシーの領収書：上の挨拶文ではなく、いちばん大きい「領収書」を標目にする（Opu 2026-12-10）。"""
    lines = [_ln("ご利用ありがとうございました", 0.04, 13.0), _ln("領収書", 0.10, 20.0),
             _ln("運賃 1,820円", 0.2, 10.0)] + _BODY
    assert sl.guess_title(lines)[0] == "領収書"


def test_title_largest_line_without_title_word():
    lines = [_ln("ご乗車ありがとうございました", 0.03, 12.0), _ln("乗車記録", 0.08, 18.0),
             _ln("車番 123", 0.15, 12.0)] + _BODY
    assert sl.guess_title(lines) == ("乗車記録", False)


def test_title_one_misread_character():
    for read, title in (("領収害", "領収書"), ("診断畫", "診断書")):
        lines = [_ln(read, 0.08, 20.0)] + _BODY
        assert sl.guess_title(lines) == (title, False)


def test_title_uniform_text_gives_nothing():
    assert sl.guess_title(_BODY)[0] == ""


def _at(text: str, y: float, x0: float, x1: float) -> sl.Line:
    return sl.Line(text=text, x0=x0, y0=y, x1=x1, y1=y + 0.015, size=11.0)


@pytest.mark.parametrize("birth", [
    [_at("昭和43年12月29日生", 0.2, 0.1, 0.4)],
    [_at("鈴木一郎 S43.12.29生まれ", 0.2, 0.1, 0.4)],
    [_at("昭和43年12月29日生（55歳）", 0.2, 0.1, 0.4)],
    [_at("昭和43年12月29日(満55歳)", 0.2, 0.1, 0.4)],
    [_at("鈴木一郎（昭和43年12月29日生）", 0.2, 0.1, 0.4)],
    [_at("昭和43年12月29日生・55歳", 0.2, 0.1, 0.4)],
    [_at("昭和43年12月29日（当時55歳）", 0.2, 0.1, 0.4)],
    [_at("生年月日（西暦）1968年12月29日", 0.2, 0.1, 0.4)],
    [_at("生年月日", 0.2, 0.1, 0.2), _at("西暦1968年12月29日", 0.2, 0.3, 0.5)],
    [_at("生年月日", 0.2, 0.1, 0.2), _at("昭和43年12月29日", 0.2, 0.3, 0.5)],
    [_at("生年月日", 0.2, 0.1, 0.2), _at("男", 0.198, 0.22, 0.24), _at("昭和43年12月29日", 0.203, 0.3, 0.5)],
])
def test_birth_date_is_not_the_document_date(birth):
    """生年月日は作成年月日にしない。発行日があればそちらを採り、なければ空にする。"""
    head = [_at("診断書", 0.08, 0.4, 0.6), _at("氏名 鈴木一郎", 0.15, 0.1, 0.3)]
    issued = [_at("令和6年10月14日", 0.8, 0.1, 0.3)]
    assert sl.guess_date(head + birth + issued, "診断書")[0] == "2024年10月14日"
    assert sl.guess_date(head + birth, "診断書")[0] == ""


@pytest.mark.parametrize("text", ["令和6年10月14日生産分", "令和6年10月14日 生徒各位", "令和6年10月14日",
                                  "令和6年10月14日 生 活 状況", "令和6年10月14日 3歳児健診",
                                  "令和6年10月14日 65歳以上の方へ", "令和6年10月14日 20歳未満"])
def test_date_before_a_word_starting_with_the_same_character_is_kept(text):
    assert sl.guess_date([_at(text, 0.1, 0.1, 0.4)])[0] == "2024年10月14日"


def test_date_label_in_a_table_row_is_the_nearest_one():
    """同じ段に「生年月日」と「発行日」が並ぶ表では、それぞれの日付のすぐ左の見出しを見る。"""
    row = [_at("生年月日", 0.2, 0.05, 0.15), _at("昭和43年12月29日", 0.2, 0.2, 0.4),
           _at("発行日", 0.2, 0.5, 0.58), _at("令和6年10月14日", 0.2, 0.6, 0.8)]
    assert sl.guess_date(row, "診断書")[:2] == ("2024年10月14日", True)


@pytest.mark.parametrize("label, between", [("有効期限", "発行後30日"), ("お支払期日", "翌月末日"), ("契約期間", "1年間")])
def test_label_of_another_cell_in_the_row_does_not_drop_the_date(label, between):
    """見出しの値が間にあるなら、その見出しは右の日付のものではない（生年月日だけは、間に性別などが入るので見る）。"""
    row = [_at(label, 0.1, 0.05, 0.15), _at(between, 0.1, 0.2, 0.35), _at("令和6年10月14日", 0.1, 0.6, 0.8)]
    assert sl.guess_date(row)[0] == "2024年10月14日"
