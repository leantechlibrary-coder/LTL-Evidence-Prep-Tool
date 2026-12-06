"""証拠番号付与（core/stamp.py）のテスト。
移植元 LTL-Evidence-Marker-Tool の test_stamp_core / test_font_embedding / test_stamp_mcp から、
MCP を通さない形に移したもの。"""
import pymupdf
import pytest

from ltl_prep.core import stamp as st

from conftest import make_pdf


def _make_blank(path, rotate=0, width=595, height=842):
    doc = pymupdf.open()
    pg = doc.new_page(width=width, height=height)
    if rotate:
        pg.set_rotation(rotate)
    doc.save(str(path))
    doc.close()


def _basefonts(path):
    with pymupdf.open(str(path)) as doc:
        return [f[3] for f in doc[0].get_fonts(full=True)]


@pytest.fixture(autouse=True)
def _fresh_font_cache():
    st._load_font.cache_clear()
    yield
    st._load_font.cache_clear()


@pytest.fixture
def stamp_dir(tmp_path):
    """分割直後を模したフォルダ（号証名のPDFと、号証の読めないPDF）。"""
    d = tmp_path / "事件A"
    d.mkdir()
    make_pdf(d / "甲001.pdf", pages=2, text="contract")
    make_pdf(d / "甲002-1.pdf", text="invoice")
    return d


# ---- 書式の契約 ----

def test_canonical_filename_format():
    assert st.make_filename("甲", 1, 0) == "甲001.pdf"
    assert st.make_filename("甲", 1, 2) == "甲001-2.pdf"
    assert st.make_filename("乙A", 12, 0) == "乙A012.pdf"


def test_canonical_stamp_text_format():
    assert st.format_stamp_text("甲", 1, 0, "num3") == "甲001"
    assert st.format_stamp_text("甲", 1, 2, "num3") == "甲001-2"
    assert st.format_stamp_text("甲", 1, 2, "gou") == "甲第1号証の2"


def test_parser_roundtrip_and_range_guard():
    assert st.parse_mints_number("甲005 標目.pdf") == ("甲", 5, 0)
    assert st.parse_mints_number("乙A001-1 契約.pdf") == ("乙A", 1, 1)
    assert st.parse_mints_number("甲001の2 見積.pdf") == ("甲", 1, 2)
    assert st.parse_mints_number("甲001-1~2 一括.pdf") is None
    assert st.parse_mints_number("甲005 取引明細（令和5年～6年）.pdf") == ("甲", 5, 0)
    assert st.parse_mints_number("メモ.pdf") is None


@pytest.mark.parametrize("bad", ["../../evil/x", "..\\..\\x", "甲/", "甲:", "疎.甲", "..", "", "疎" * 11, "甲\x00"])
def test_validate_prefix_rejects(bad):
    assert st.validate_prefix(bad) is None


def test_validate_prefix_accepts():
    assert st.validate_prefix("疎甲") == "疎甲"
    assert st.validate_prefix("資料") == "資料"
    assert st.validate_prefix("乙ａ") == "乙A"


# ---- フォント ----

def test_stamp_embeds_ltl_font(tmp_path):
    src, dst = tmp_path / "s.pdf", tmp_path / "甲001.pdf"
    _make_blank(src)
    st.stamp_one(str(src), dst, "甲001")
    assert any("LTL" in bf for bf in _basefonts(dst))


def test_embedded_stamp_is_searchable_and_verified(tmp_path):
    src, dst = tmp_path / "s.pdf", tmp_path / "乙A003-2.pdf"
    _make_blank(src)
    st.stamp_one(str(src), dst, "乙A003-2")
    with pymupdf.open(str(dst)) as doc:
        assert doc[0].search_for("乙A003-2")
        assert st.verify_stamp(doc[0], "乙A003-2", 16)


def test_fallback_when_font_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "_find_font_file", lambda: None)
    st._load_font.cache_clear()
    assert st.resolve_stamp_font("甲001") == ("japan", None, None)
    src, dst = tmp_path / "s.pdf", tmp_path / "甲001.pdf"
    _make_blank(src)
    st.stamp_one(str(src), dst, "甲001")
    assert not any("LTL" in bf for bf in _basefonts(dst))


def test_fallback_on_uncovered_glyph(tmp_path):
    name, file, _ = st.resolve_stamp_font("あて001")
    assert name == "japan" and file is None
    name2, file2, _ = st.resolve_stamp_font("疎甲第10号証の2")
    assert name2 == st._FONT_PDFNAME and file2 is not None
    src, dst = tmp_path / "s.pdf", tmp_path / "あて001.pdf"
    _make_blank(src)
    st.stamp_one(str(src), dst, "あて001")


def test_embedded_font_on_rotated_page(tmp_path):
    src, dst = tmp_path / "r.pdf", tmp_path / "甲005.pdf"
    _make_blank(src, rotate=270, width=842, height=595)
    st.stamp_one(str(src), dst, "甲005")
    assert any("LTL" in bf for bf in _basefonts(dst))


def test_subsetting_keeps_output_small(tmp_path):
    src, dst = tmp_path / "s.pdf", tmp_path / "甲001.pdf"
    _make_blank(src)
    st.stamp_one(str(src), dst, "甲001")
    assert dst.stat().st_size < 30_000


# ---- 安全性 ----

def test_stamp_one_refuses_overwrite(tmp_path):
    src, dst = tmp_path / "s.pdf", tmp_path / "甲001.pdf"
    _make_blank(src)
    dst.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        st.stamp_one(str(src), dst, "甲001")
    assert dst.read_bytes() == b"existing"


def test_stamp_one_rejects_encrypted(tmp_path):
    src, dst = tmp_path / "enc.pdf", tmp_path / "甲001.pdf"
    doc = pymupdf.open()
    doc.new_page()
    doc.save(str(src), encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="u")
    doc.close()
    with pytest.raises(ValueError, match="パスワード"):
        st.stamp_one(str(src), dst, "甲001")
    assert not dst.exists()


# ---- 計画と実行 ----

def test_plan_reads_numbers_and_flags_auto(stamp_dir):
    make_pdf(stamp_dir / "スキャン.pdf")
    res = st.plan_stamps(str(stamp_dir))
    by_src = {e["src_name"]: e for e in res["plan"]}
    assert by_src["甲001.pdf"]["source"] == "filename"
    assert by_src["甲002-1.pdf"]["evidence_number"] == "甲002-1"
    assert by_src["スキャン.pdf"]["source"] == "auto" and by_src["スキャン.pdf"]["flag"] == "[要確認]"
    assert res["warnings"]


def test_execute_stamps_outputs_and_source_intact(stamp_dir):
    before = {p.name: p.read_bytes() for p in stamp_dir.iterdir()}
    res = st.plan_stamps(str(stamp_dir))
    out = st.execute_stamps(res["plan"], str(stamp_dir))
    assert out["failed"] == []
    assert sorted(out["files"]) == ["甲001.pdf", "甲002-1.pdf"]
    assert out["output_dir"].endswith("事件A_番号付")
    with pymupdf.open(out["output_dir"] + "/甲001.pdf") as doc:
        assert doc.page_count == 2 and st.verify_stamp(doc[0], "甲001", 16)
    assert {p.name: p.read_bytes() for p in stamp_dir.iterdir()} == before


def test_execute_stamps_corrupt_file_fails_alone(stamp_dir):
    (stamp_dir / "甲003.pdf").write_bytes(b"broken")
    res = st.plan_stamps(str(stamp_dir))
    out = st.execute_stamps(res["plan"], str(stamp_dir))
    assert len(out["files"]) == 2 and [f["src"] for f in out["failed"]] == ["甲003.pdf"]
