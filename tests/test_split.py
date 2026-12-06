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
    out = tmp_path / "スキャン束_分割"
    assert res.output_dir == str(out)
    assert _page_texts(out / "スキャン束_002.pdf") == ["page p3", "page p4"]
    assert src.read_bytes() == before


def test_split_twice_makes_new_folder(tmp_path):
    src = tmp_path / "束.pdf"
    make_pdf(src, pages=2)
    r1 = split.split_pdf(str(src), [1])
    r2 = split.split_pdf(str(src), [1])
    assert r1.output_dir != r2.output_dir and r2.output_dir.endswith("束_分割_2")


def test_split_rejects_encrypted(tmp_path):
    src = tmp_path / "enc.pdf"
    doc = pymupdf.open()
    doc.new_page()
    doc.new_page()
    doc.save(str(src), encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="u")
    doc.close()
    with pytest.raises(ValueError, match="パスワード"):
        split.split_pdf(str(src), [1])
    assert not (tmp_path / "enc_分割").exists()


def test_split_rejects_bad_split_point_before_creating_folder(tmp_path):
    src = tmp_path / "束.pdf"
    make_pdf(src, pages=2)
    with pytest.raises(ValueError, match="範囲外"):
        split.split_pdf(str(src), [5])
    assert not (tmp_path / "束_分割").exists()


def test_split_missing_file(tmp_path):
    with pytest.raises(ValueError):
        split.split_pdf(str(tmp_path / "none.pdf"), [1])
