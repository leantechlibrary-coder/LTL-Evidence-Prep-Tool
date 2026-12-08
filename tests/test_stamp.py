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


def _make_crop_outside(path, mediabox, cropbox, rotate=0):
    """表示範囲（CropBox）が用紙（MediaBox）からはみ出したPDF（スキャナ等の出力にある）。"""
    doc = pymupdf.open()
    pg = doc.new_page()
    pg.draw_rect(pymupdf.Rect(0, 0, 2000, 2000), color=None, fill=(0.9, 0.6, 0.3))
    doc.xref_set_key(pg.xref, "MediaBox", "[%g %g %g %g]" % mediabox)
    doc.xref_set_key(pg.xref, "CropBox", "[%g %g %g %g]" % cropbox)
    doc.xref_set_key(pg.xref, "Rotate", str(rotate))
    doc.save(str(path))
    doc.close()


@pytest.mark.parametrize("mediabox, cropbox", [
    ((0, 0, 595, 842), (0, 0, 1000, 1000)),        # 用紙より大きい
    ((0, 0, 595, 842), (300, 400, 900, 1200)),     # 右上へずれている
    ((100, 200, 695, 1042), (0, 0, 1000, 1000)),   # 用紙の原点が0でない
    ((-50, -50, 545, 792), (-100, -100, 400, 500)),
])
@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_stamp_when_cropbox_exceeds_mediabox(tmp_path, mediabox, cropbox, rotate):
    """回帰（2026-12-07）：CropBox がはみ出したページで、刻印が用紙の外に入り検出できなかった。"""
    src, dst = tmp_path / "s.pdf", tmp_path / "甲005.pdf"
    _make_crop_outside(src, mediabox, cropbox, rotate)
    with pymupdf.open(str(src)) as doc:
        rect_before = doc[0].rect
        pix_before = doc[0].get_pixmap().samples
    st.stamp_one(str(src), dst, "甲005")           # 検出できなければ RuntimeError
    with pymupdf.open(str(dst)) as doc:
        page = doc[0]
        assert page.rect == rect_before               # 見えている範囲は変えない
        hits = page.search_for("甲005")
        assert hits and all(page.rect.contains(h * page.rotation_matrix) for h in hits)
    # 直すのは刻印するコピーだけ。元ファイルの見た目もそのまま
    with pymupdf.open(str(src)) as doc:
        assert doc[0].get_pixmap().samples == pix_before


def test_fit_cropbox_keeps_normal_pages_untouched():
    from ltl_prep.core import pagebox
    doc = pymupdf.open()
    doc.new_page()
    assert pagebox.fit_cropbox_to_mediabox(doc, 0) is False
    assert doc.xref_get_key(doc[0].xref, "CropBox")[0] == "null"


def test_fit_cropbox_rejects_crop_outside_paper():
    from ltl_prep.core import pagebox
    doc = pymupdf.open()
    pg = doc.new_page()
    doc.xref_set_key(pg.xref, "CropBox", "[1000 1000 1200 1200]")
    doc = pymupdf.open("pdf", doc.tobytes())
    with pytest.raises(ValueError):
        pagebox.fit_cropbox_to_mediabox(doc, 0)


_OCR_CHARS = "領収書運賃料金合計税込交通事故証明書東京都多摩区日時場所甲乙丙005123-－！’ABC"


def _make_ocr_like(path, seed=0, n=60):
    """OCR済みスキャンに似せたページ：見えない文字（3 Tr）が、極端な横幅の伸縮（Tz）や
    大小ばらばらの文字の大きさで散らばっている。MuPDF の検索が刻印を見落とした実例（2026-12-08、
    墨消し済みの交通事故証明書）と同じ症状を出す。"""
    import random
    rnd = random.Random(seed)
    doc = pymupdf.open()
    pg = doc.new_page(width=594, height=840.6)
    pg.insert_text((0, 0), " ", fontname="japan", fontsize=1)   # フォントを登録するだけ
    fname = pg.get_fonts()[0][4]
    ops = ["q BT 3 Tr"]
    for _ in range(n):
        tz = rnd.choice([0, 6.5, 63, 76, 96, 129, 144, 166, 186, 199])
        fs = rnd.choice([1.68, 7, 8.4, 10, 16, 19, 61])
        txt = "".join(rnd.choice(_OCR_CHARS) for _ in range(rnd.randint(1, 8)))
        hexs = "".join(f"{ord(c):04X}" for c in txt)
        ops.append(f"{tz} Tz /{fname} {fs} Tf 1 0 0 1 {rnd.uniform(20, 580):.2f} "
                   f"{rnd.uniform(100, 830):.2f} Tm <{hexs}> Tj")
    ops.append("ET Q")
    doc.update_stream(pg.get_contents()[0], " ".join(ops).encode())
    doc.save(str(path))
    doc.close()


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 6])
def test_stamp_on_ocr_text_layer(tmp_path, seed):
    """回帰（2026-12-08）：OCRの見えない文字層があるPDFで、刻印は入っているのに
    ページ全体の検索（search_for）が見落とし、「右上から検出できません」で止まっていた。"""
    src, dst = tmp_path / "s.pdf", tmp_path / "甲005.pdf"
    _make_ocr_like(src, seed)
    st.stamp_one(str(src), dst, "甲005")
    with pymupdf.open(str(dst)) as doc:
        page = doc[0]
        assert st.verify_stamp(page, "甲005", 16)
        drawn = [s for s in page.get_texttrace() if s["type"] == 0 and "LTL" in s["font"]]
        assert "".join(chr(c[0]) for c in drawn[-1]["chars"]) == "甲005"


def _page_with_text(text, point, render_mode=0, fontsize=16):
    doc = pymupdf.open()
    pg = doc.new_page()
    pg.insert_text(point, text, fontname="japan", fontsize=fontsize, render_mode=render_mode)
    return pymupdf.open("pdf", doc.tobytes())


def test_verify_ignores_invisible_ocr_text_in_corner():
    """右上に OCR の見えない「甲005」があっても、刻印が見えなければ合格にしない。"""
    tw = st.stamp_text_length("甲005", 16)
    doc = _page_with_text("甲005", (595 - 25 - tw, 30), render_mode=3)
    assert doc[0].search_for("甲005")               # 文字としてはある
    assert not st.verify_stamp(doc[0], "甲005", 16)  # でも見えない


def test_verify_rejects_same_text_elsewhere():
    doc = _page_with_text("甲005", (72, 400))
    assert not st.verify_stamp(doc[0], "甲005", 16)


def test_stamp_retries_with_flattened_page(tmp_path, monkeypatch):
    """1回目の検証に通らなければ、1ページ目をまとめて描き直して押し直す。"""
    calls = []
    real = st.verify_stamp

    def flaky(page, text, size, *a, **k):
        calls.append(1)
        return len(calls) > 1 and real(page, text, size, *a, **k)

    monkeypatch.setattr(st, "verify_stamp", flaky)
    src, dst = tmp_path / "s.pdf", tmp_path / "甲001.pdf"
    make_pdf(src, pages=2, text="contract")
    st.stamp_one(str(src), dst, "甲001")
    assert len(calls) == 2
    with pymupdf.open(str(dst)) as doc:
        assert doc.page_count == 2 and "contract" in doc[0].get_text()
        assert doc[0].get_xobjects()                  # 1ページ目は図にまとめた
        assert real(doc[0], "甲001", 16)


def test_stamp_failure_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "verify_stamp", lambda *a, **k: False)
    src, dst = tmp_path / "s.pdf", tmp_path / "甲001.pdf"
    _make_blank(src)
    with pytest.raises(RuntimeError):
        st.stamp_one(str(src), dst, "甲001")
    assert not dst.exists()


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_flatten_keeps_appearance(rotate):
    doc = pymupdf.open()
    pg = doc.new_page(width=842, height=595)
    pg.draw_rect(pymupdf.Rect(10, 10, 200, 100), color=(0, 0, 1), fill=(1, 1, 0))
    pg.insert_text((50, 300), "Hello 証拠", fontname="japan", fontsize=20)
    pg.add_highlight_annot(pymupdf.Rect(50, 280, 150, 305))
    pg.set_rotation(rotate)
    data = doc.tobytes()
    before = pymupdf.open("pdf", data)[0]
    flat = pymupdf.open("pdf", data)
    st._flatten_first_page(flat)
    after = pymupdf.open("pdf", flat.tobytes())[0]
    assert after.rect == before.rect
    a, b = before.get_pixmap(dpi=50).samples, after.get_pixmap(dpi=50).samples
    assert sum(abs(x - y) for x, y in zip(a, b)) / len(a) < 2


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


# --- 画面用：並び順での採番 -------------------------------------------------------

from ltl_prep.core.stamp import (  # noqa: E402
    build_order_plan, list_pdfs, number_in_order, execute_stamps as _exec,
)


@pytest.mark.parametrize("flags, start, expected", [
    ([], 1, []),
    ([False, False, False], 1, [(1, 0), (2, 0), (3, 0)]),
    # 枝番の直前は「の1」、印の付いたものが「の2」以降（移植元と同じ）
    ([False, True, False], 1, [(1, 1), (1, 2), (2, 0)]),
    ([False, True, True, False, True], 3, [(3, 1), (3, 2), (3, 3), (4, 1), (4, 2)]),
    # 先頭は印があっても枝番にしない
    ([True, False], 1, [(1, 0), (2, 0)]),
    ([True, True], 1, [(1, 1), (1, 2)]),
])
def test_number_in_order(flags, start, expected):
    assert number_in_order(flags, start) == expected


@pytest.mark.parametrize("start", [0, -1, 10000, True, "1", 1.0])
def test_number_in_order_rejects_bad_start(start):
    with pytest.raises(ValueError):
        number_in_order([False], start)


def test_number_in_order_rejects_overflow():
    with pytest.raises(ValueError):
        number_in_order([False, False], 9999)


def test_list_pdfs_natural_order(tmp_path):
    for n in ("束_10.pdf", "束_2.pdf", "束_1.PDF", "メモ.txt"):
        (tmp_path / n).write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "束_0.pdf").write_bytes(b"x")
    assert [p.name for p in list_pdfs(str(tmp_path))] == ["束_1.PDF", "束_2.pdf", "束_10.pdf"]
    with pytest.raises(ValueError):
        list_pdfs(str(tmp_path / "none"))


def test_build_order_plan(tmp_path):
    entries = [
        {"path": str(tmp_path / "a.pdf"), "branch": False, "rotate": 0},
        {"path": str(tmp_path / "b.pdf"), "branch": True, "rotate": 450},
        {"path": str(tmp_path / "c.pdf"), "branch": False},
    ]
    plan = build_order_plan(entries, "乙", 2, "gou")
    assert [e["evidence_number"] for e in plan] == ["乙第2号証の1", "乙第2号証の2", "乙第3号証"]
    assert [e["out_name"] for e in plan] == ["乙002-1.pdf", "乙002-2.pdf", "乙003.pdf"]
    assert [e["rotate"] for e in plan] == [0, 90, 0]
    assert plan[0]["src_name"] == "a.pdf"
    # num3 書式と当事者記号の正規化
    assert build_order_plan(entries[:1], "乙ａ")[0]["evidence_number"] == "乙A001"


@pytest.mark.parametrize("prefix", ["", "../甲", "甲/", "a" * 11, "甲\x00"])
def test_build_order_plan_rejects_bad_prefix(tmp_path, prefix):
    with pytest.raises(ValueError):
        build_order_plan([{"path": str(tmp_path / "a.pdf")}], prefix)


def test_build_order_plan_rejects_bad_rotation(tmp_path):
    with pytest.raises(ValueError):
        build_order_plan([{"path": str(tmp_path / "a.pdf"), "rotate": 45}], "甲")


def test_execute_order_plan_with_progress(tmp_path):
    src = tmp_path / "束_分割"
    src.mkdir()
    for n in ("束_001.pdf", "束_002.pdf", "束_003.pdf"):
        make_pdf(src / n)
    entries = [{"path": str(p), "branch": i == 1} for i, p in enumerate(list_pdfs(str(src)))]
    plan = build_order_plan(entries, "甲")
    seen = []
    res = _exec(plan, str(src), progress=lambda d, t: seen.append((d, t)))
    assert res["failed"] == []
    assert res["files"] == ["甲001-1.pdf", "甲001-2.pdf", "甲002.pdf"]
    assert seen[0] == (0, 3) and seen[-1] == (3, 3)
    assert sorted(p.name for p in src.iterdir()) == ["束_001.pdf", "束_002.pdf", "束_003.pdf"]


def test_execute_refuses_duplicate_out_names(tmp_path):
    """同じ号証になるファイルが2つあれば、どちらも書かない（レビュー H3）。"""
    import pymupdf
    from ltl_prep.core import stamp as ST
    for name in ("甲001.pdf", "甲第1号証.pdf", "甲002.pdf"):
        doc = pymupdf.open(); doc.new_page(); doc.save(str(tmp_path / name)); doc.close()
    plan = ST.plan_stamps(str(tmp_path))["plan"]
    res = ST.execute_stamps(plan, str(tmp_path), do_print=False)
    assert len(res["failed"]) == 2 and len(res["files"]) == 1


def test_annotation_over_stamp_is_baked_so_stamp_shows(tmp_path):
    """右上に白い四角の注釈があっても、刻印が見える（レビュー H6）。"""
    import pymupdf
    from ltl_prep.core import stamp as ST
    src = tmp_path / "a.pdf"
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    a = p.add_rect_annot(pymupdf.Rect(395, 0, 595, 80))
    a.set_colors(stroke=(1, 1, 1), fill=(1, 1, 1))
    a.update()
    doc.save(str(src)); doc.close()
    dst = tmp_path / "out.pdf"
    ST.stamp_one(str(src), dst, "甲001")
    with pymupdf.open(str(dst)) as out:
        page = out[0]
        assert page.first_annot is None
        pix = page.get_pixmap(clip=pymupdf.Rect(395, 0, 595, 80), annots=True)
        red = sum(1 for i in range(0, len(pix.samples), pix.n)
                  if pix.samples[i] > 200 and pix.samples[i + 1] < 80 and pix.samples[i + 2] < 80)
        assert red > 20
