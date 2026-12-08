import pymupdf
import pytest

from ltl_prep.core import split

from conftest import make_pdf


def _page_texts(path):
    with pymupdf.open(str(path)) as doc:
        return [pg.get_text().strip() for pg in doc]


@pytest.mark.parametrize("count, starts, expected", [
    (10, [3, 7], [(0, 2), (3, 6), (7, 9)]),
    (10, [7, 3, 3], [(0, 2), (3, 6), (7, 9)]),      # 順不同・重複
    (10, [0], [(0, 9)]),                           # 先頭は無視
    (10, [], [(0, 9)]),
    (3, [1, 2], [(0, 0), (1, 1), (2, 2)]),
])
def test_compute_ranges(count, starts, expected):
    assert split.compute_ranges(count, starts) == expected


@pytest.mark.parametrize("starts", [[10], [-1], ["3"], [1.5], [True]])
def test_compute_ranges_rejects_bad_input(starts):
    with pytest.raises(ValueError):
        split.compute_ranges(10, starts)


def test_split_outputs_and_source_intact(tmp_path):
    src = tmp_path / "スキャン束.pdf"
    make_pdf(src, pages=5, text="page")
    before = src.read_bytes()
    res = split.split_pdf(str(src), [2, 4])
    assert res.files == ["スキャン束_001.pdf", "スキャン束_002.pdf", "スキャン束_003.pdf"]
    assert res.ranges == [(0, 1), (2, 3), (4, 4)]
    out = tmp_path / "スキャン束_書証準備" / "1_分割"
    assert res.output_dir == str(out)
    assert _page_texts(out / "スキャン束_002.pdf") == ["page p3", "page p4"]
    assert src.read_bytes() == before


def test_split_twice_makes_new_folder(tmp_path):
    src = tmp_path / "束.pdf"
    make_pdf(src, pages=2)
    r1 = split.split_pdf(str(src), [1])
    r2 = split.split_pdf(str(src), [1])
    assert r1.output_dir != r2.output_dir
    assert r2.output_dir == str(tmp_path / "束_書証準備_2" / "1_分割")


def test_split_rejects_encrypted(tmp_path):
    src = tmp_path / "enc.pdf"
    doc = pymupdf.open()
    doc.new_page()
    doc.new_page()
    doc.save(str(src), encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="u")
    doc.close()
    with pytest.raises(ValueError, match="パスワード"):
        split.split_pdf(str(src), [1])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["enc.pdf"]


def test_split_rejects_bad_split_point_before_creating_folder(tmp_path):
    src = tmp_path / "束.pdf"
    make_pdf(src, pages=2)
    with pytest.raises(ValueError, match="範囲外"):
        split.split_pdf(str(src), [5])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["束.pdf"]


def test_split_missing_file(tmp_path):
    with pytest.raises(ValueError):
        split.split_pdf(str(tmp_path / "none.pdf"), [1])


# --- 画面用の関数 ---

def test_inspect_pdf_returns_page_sizes(tmp_path):
    from ltl_prep.core.split import inspect_pdf
    src = tmp_path / "束.pdf"
    make_pdf(src, pages=3)
    sizes = inspect_pdf(str(src))
    assert len(sizes) == 3 and sizes[0] == (595, 842)


def test_inspect_pdf_rejects_non_pdf(tmp_path):
    import pytest
    from ltl_prep.core.split import inspect_pdf
    bad = tmp_path / "x.pdf"
    bad.write_bytes(b"not a pdf")
    with pytest.raises(ValueError):
        inspect_pdf(str(bad))
    with pytest.raises(ValueError):
        inspect_pdf(str(tmp_path / "none.pdf"))


def test_inspect_pdf_rejects_password(tmp_path):
    import pymupdf
    import pytest
    from ltl_prep.core.split import inspect_pdf
    src = tmp_path / "pw.pdf"
    doc = pymupdf.open()
    doc.new_page()
    doc.save(str(src), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    doc.close()
    with pytest.raises(ValueError, match="パスワード"):
        inspect_pdf(str(src))


def test_iter_thumbnails_sizes_and_stop(tmp_path):
    from ltl_prep.core.split import MAX_THUMB_WIDTH, iter_thumbnails
    src = tmp_path / "束.pdf"
    make_pdf(src, pages=4)
    out = list(iter_thumbnails(str(src), 100))
    assert [o[0] for o in out] == [0, 1, 2, 3]
    i, w, h, stride, data = out[0]
    assert w == 100 and h > w and len(data) == stride * h
    # 中止
    calls = iter([False, False, True])
    assert len(list(iter_thumbnails(str(src), 100, lambda: next(calls)))) == 2
    # 幅の上限
    assert next(iter_thumbnails(str(src), 99999))[1] == MAX_THUMB_WIDTH


def test_iter_thumbnails_does_not_modify_source(tmp_path):
    from ltl_prep.core.split import iter_thumbnails
    src = tmp_path / "束.pdf"
    make_pdf(src, pages=2)
    before = src.read_bytes()
    list(iter_thumbnails(str(src), 80))
    assert src.read_bytes() == before


def test_render_page_one_page(tmp_path):
    src = tmp_path / "束.pdf"
    make_pdf(src, pages=3)
    count, w, h, stride, data = split.render_page(str(src), 2, 300)
    assert count == 3 and w == 300 and h > w and len(data) == stride * h
    # 上限より大きい幅は上限に丸める
    assert split.render_page(str(src), 0, 99999)[1] == split.MAX_PREVIEW_WIDTH


@pytest.mark.parametrize("index", [-1, 3, True, 1.0])
def test_render_page_rejects_bad_index(tmp_path, index):
    src = tmp_path / "束.pdf"
    make_pdf(src, pages=3)
    with pytest.raises(ValueError):
        split.render_page(str(src), index, 300)


def test_render_page_broken_file(tmp_path):
    src = tmp_path / "壊れ.pdf"
    src.write_bytes(b"not a pdf")
    with pytest.raises(ValueError):
        split.render_page(str(src), 0, 300)


def test_view_zoom_caps_pixels():
    """細長いページでも1ページの画素数に上限がある（レビュー M3）。"""
    import pymupdf
    from ltl_prep.core import pagebox
    z = pagebox.view_zoom(pymupdf.Rect(0, 0, 100, 14400), 600)
    assert 100 * z * 14400 * z <= pagebox.MAX_VIEW_PIXELS + 1
    assert pagebox.view_zoom(pymupdf.Rect(0, 0, 595, 842), 600) == 600 / 595
