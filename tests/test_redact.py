"""墨消し（core/redact.py）のテスト。"""
from pathlib import Path

import pymupdf
import pytest

from ltl_prep.core import redact
from ltl_prep.core.redact import Box


def _doc_with(path: Path, *, rotate: int = 0, image: bool = False, pages: int = 2):
    """1ページ目の上に「HIDDEN」、下に「KEEPME」。2ページ目に「PAGE2」。"""
    doc = pymupdf.open()
    for i in range(pages):
        p = doc.new_page(width=595, height=842)
        if i == 0:
            p.insert_text((72, 100), "HIDDEN", fontsize=20)
            p.insert_text((72, 600), "KEEPME", fontsize=20)
            if image:
                pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 50, 50), False)
                pix.clear_with(255)
                p.insert_image(pymupdf.Rect(300, 300, 400, 400), pixmap=pix)
            p.add_text_annot((72, 700), "注釈の中の名前")
            if rotate:
                p.set_rotation(rotate)
        else:
            p.insert_text((72, 100), f"PAGE{i + 1}", fontsize=20)
    doc.set_metadata({"author": "山田太郎", "title": "秘密"})
    doc.save(str(path))
    doc.close()


def _word_rect(path: Path, page: int, word: str) -> pymupdf.Rect:
    """表示の向きでの、その語の位置。"""
    with pymupdf.open(str(path)) as doc:
        p = doc[page]
        for w in p.get_text("words"):
            if w[4] == word:
                return pymupdf.Rect(w[:4]) * p.rotation_matrix
    raise AssertionError(word)


def _box(page: int, r: pymupdf.Rect, pad: float = 2) -> Box:
    return Box(page, r.x0 - pad, r.y0 - pad, r.x1 + pad, r.y1 + pad)


def _text(path: str, page: int) -> str:
    with pymupdf.open(path) as doc:
        return doc[page].get_text()


def test_redacts_text_and_rasterizes_only_that_page(tmp_path):
    src = tmp_path / "束.pdf"
    _doc_with(src)
    before = src.read_bytes()
    res = redact.redact_pdf(str(src), [_box(0, _word_rect(src, 0, "HIDDEN"))])

    assert Path(res.output_dir).name == "0_墨消し"
    assert Path(res.output_dir).parent.name == "束_書証準備"
    assert Path(res.output_file).name == "束_墨消し.pdf"
    assert res.pages == [0] and res.box_count == 1
    assert src.read_bytes() == before                    # 元ファイルは変わらない

    with pymupdf.open(res.output_file) as out:
        assert out.page_count == 2
        p1 = out[0]
        assert p1.get_text().strip() == ""               # 墨消ししたページは画像だけ
        assert len(p1.get_images()) == 1 and not p1.get_fonts()
        assert not list(p1.annots())                     # 注釈も残らない
        assert "PAGE2" in out[1].get_text()              # 他のページの文字は残る
        assert not out.metadata.get("author") and not out.metadata.get("title")
        # 「KEEPME」は画像の上で見えている（白ではない画素がある）
        r = _word_rect(src, 0, "KEEPME")
        pix = p1.get_pixmap(clip=r, colorspace=pymupdf.csGRAY)
        assert min(pix.samples) < 128


def test_redacted_area_is_black(tmp_path):
    src = tmp_path / "a.pdf"
    _doc_with(src)
    box = Box(0, 100, 200, 300, 260)
    res = redact.redact_pdf(str(src), [box])
    with pymupdf.open(res.output_file) as out:
        pix = out[0].get_pixmap(clip=pymupdf.Rect(110, 210, 290, 250), colorspace=pymupdf.csGRAY)
        assert max(pix.samples) <= redact.DARK_LIMIT


def test_rotated_page_uses_displayed_coordinates(tmp_path):
    src = tmp_path / "rot.pdf"
    _doc_with(src, rotate=90)
    r = _word_rect(src, 0, "HIDDEN")
    res = redact.redact_pdf(str(src), [_box(0, r)])
    with pymupdf.open(res.output_file) as out, pymupdf.open(str(src)) as orig:
        assert out[0].rect == orig[0].rect               # 見た目の向き・大きさは同じ
        pix = out[0].get_pixmap(clip=r, colorspace=pymupdf.csGRAY)
        assert max(pix.samples) <= redact.DARK_LIMIT


def test_apply_redactions_removes_underlying_content(tmp_path):
    """画像化の前の段階で、文字と画像の画素が中身ごと消えていること（2重の1つ目）。"""
    src = tmp_path / "img.pdf"
    _doc_with(src, image=True)
    with pymupdf.open(str(src)) as doc:
        r = _word_rect(src, 0, "HIDDEN")
        by_page = redact.normalize_boxes([_box(0, r), Box(0, 300, 300, 400, 400)], [p.rect for p in doc])
        page = doc[0]
        for rr in by_page[0]:
            page.add_redact_annot(rr, fill=redact.BLACK)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)
        assert "HIDDEN" not in page.get_text() and "KEEPME" in page.get_text()


def test_box_on_second_page_only(tmp_path):
    src = tmp_path / "p2.pdf"
    _doc_with(src)
    res = redact.redact_pdf(str(src), [_box(1, _word_rect(src, 1, "PAGE2"))])
    assert res.pages == [1]
    assert "HIDDEN" in _text(res.output_file, 0)         # 1ページ目は元のまま
    assert _text(res.output_file, 1).strip() == ""


def test_no_overwrite_makes_new_folder(tmp_path):
    src = tmp_path / "b.pdf"
    _doc_with(src)
    a = redact.redact_pdf(str(src), [Box(0, 10, 10, 50, 50)])
    b = redact.redact_pdf(str(src), [Box(0, 10, 10, 50, 50)])
    assert a.output_dir != b.output_dir and Path(b.output_dir).parent.name == "b_書証準備_2"


@pytest.mark.parametrize("boxes,msg", [
    ([], "範囲がありません"),
    ([Box(5, 0, 0, 10, 10)], "ページがPDFにありません"),
    ([Box(0, float("nan"), 0, 10, 10)], "座標"),
    ([Box(0, 700, 900, 800, 1000)], "ページの外"),
    ([Box(0, 10, 10, 10.5, 50)], "小さすぎる"),
    ([(0, 1, 2, 3, 4)], "形式"),
])
def test_bad_boxes_rejected(tmp_path, boxes, msg):
    src = tmp_path / "c.pdf"
    _doc_with(src)
    with pytest.raises(ValueError, match=msg):
        redact.redact_pdf(str(src), boxes)
    assert not (tmp_path / "c_書証準備").exists()          # 出力フォルダも作らない


def test_box_partly_outside_is_clipped(tmp_path):
    src = tmp_path / "d.pdf"
    _doc_with(src)
    res = redact.redact_pdf(str(src), [Box(0, -50, -50, 200, 130)])  # 逆向き・はみ出しは収める
    assert "HIDDEN" not in _text(res.output_file, 0)


def test_password_pdf_rejected(tmp_path):
    src = tmp_path / "pw.pdf"
    doc = pymupdf.open()
    doc.new_page()
    doc.save(str(src), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
    doc.close()
    with pytest.raises(ValueError, match="パスワード"):
        redact.redact_pdf(str(src), [Box(0, 0, 0, 10, 10)])


def test_check_failure_writes_nothing(tmp_path, monkeypatch):
    src = tmp_path / "e.pdf"
    _doc_with(src)

    def leaky(doc, by_page):                              # 墨消しを忘れた作りを模す
        return doc.tobytes()
    monkeypatch.setattr(redact, "build_redacted", leaky)
    with pytest.raises(redact.RedactionCheckError):
        redact.redact_pdf(str(src), [_box(0, _word_rect(src, 0, "HIDDEN"))])
    assert not (tmp_path / "e_書証準備").exists()


def test_render_page_size(tmp_path):
    src = tmp_path / "f.pdf"
    _doc_with(src, rotate=90)
    w, h, stride, data = redact.render_page(str(src), 0, 400)
    assert w == 400 and h == round(400 * 595 / 842) and len(data) == stride * h
    with pytest.raises(ValueError):
        redact.render_page(str(src), 9, 400)


def test_split_after_redact_uses_same_workspace(tmp_path):
    """墨消しの出力を分けると、同じ作業フォルダの 1_分割 に入る（フォルダが増えない）。"""
    from ltl_prep.core import split
    src = tmp_path / "束.pdf"
    _doc_with(src)
    res = redact.redact_pdf(str(src), [Box(0, 10, 10, 50, 50)])
    out = split.split_pdf(res.output_file, [1])
    assert Path(out.output_dir) == Path(res.output_dir).parent / "1_分割"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["束.pdf", "束_書証準備"]


def test_unredacted_pages_drop_attachments_and_notes(tmp_path):
    """墨消ししないページの添付・メモ注釈も出力に残さない（レビュー H1）。見える注釈は焼き込む。"""
    src = tmp_path / "束.pdf"
    doc = pymupdf.open()
    for i in range(3):
        p = doc.new_page(width=595, height=842)
        p.insert_text((72, 100), f"PAGE{i + 1}", fontsize=20)
    p = doc[2]
    p.add_file_annot((100, 300), b"client secret memo", "memo.txt")
    p.add_text_annot((100, 400), "依頼者のメモ")
    fr = p.add_freetext_annot(pymupdf.Rect(100, 500, 300, 540), "VISIBLE", fontsize=14)
    fr.update()
    doc.embfile_add("other.txt", b"other file")
    doc.save(str(src))
    doc.close()

    res = redact.redact_pdf(str(src), [_box(0, _word_rect(src, 0, "PAGE1"))])
    raw = Path(res.output_file).read_bytes()
    assert b"client secret memo" not in raw
    with pymupdf.open(res.output_file) as out:
        assert out.embfile_count() == 0
        for page in out:
            assert page.first_annot is None and page.first_widget is None
        assert "依頼者のメモ" not in out[2].get_text()
        assert "VISIBLE" in out[2].get_text()      # 見える注釈は中身として残る
        assert "PAGE3" in out[2].get_text()
