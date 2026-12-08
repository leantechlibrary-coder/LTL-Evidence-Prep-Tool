"""ローカルOCR。モデル（src/ltl_prep/models）がないときは飛ばす（tools/fetch_ocr_models.py で取得）。"""
import pymupdf
import pytest

from ltl_prep.core import ocr

needs_models = pytest.mark.skipif(not ocr.available(), reason="OCRのモデルがありません")


def _image_page(doc, lines, rotate_page=0):
    """文字を描いてから画像にしたページ（テキスト層なし）を doc に足す。"""
    src = pymupdf.open()
    p = src.new_page()
    for (x, y), text, size, *rot in lines:
        p.insert_text((x, y), text, fontsize=size, fontname="japan", rotate=rot[0] if rot else 0)
    pix = p.get_pixmap(dpi=200)
    if rotate_page:
        q = doc.new_page(width=842, height=595)
        q.insert_image(q.rect, pixmap=pix, rotate=rotate_page)
        q.set_rotation(rotate_page)
    else:
        q = doc.new_page()
        q.insert_image(q.rect, pixmap=pix)
    return q


def test_components_finds_boxes():
    import numpy as np
    m = np.zeros((10, 12), dtype=bool)
    m[1:3, 1:4] = True
    m[3, 4] = True          # 斜めにつながる
    m[6:9, 8:11] = True
    assert sorted(ocr._components(m)) == [(1, 1, 3, 4), (6, 8, 8, 10)]


def test_unavailable_without_models(tmp_path):
    assert not ocr.available(tmp_path)
    doc = pymupdf.open()
    with pytest.raises(RuntimeError):
        ocr.read_page(doc.new_page(), model_dir=tmp_path)


@needs_models
def test_read_page_top_only():
    doc = pymupdf.open()
    page = _image_page(doc, [((150, 90), "金銭消費貸借契約書", 24), ((400, 60), "甲第3号証", 14),
                             ((72, 165), "令和6年4月1日", 11), ((72, 700), "下の方の文字", 14)])
    assert page.get_text().strip() == ""
    lines = ocr.read_page(page, top_ratio=0.3)
    texts = [ln.text for ln in lines]
    assert "金銭消費貸借契約書" in texts and "甲第3号証" in texts
    assert not any("下の方" in t for t in texts)          # 上部だけ読む
    title = next(ln for ln in lines if ln.text == "金銭消費貸借契約書")
    assert 140 < title.rect[0] < 160 and 60 < title.rect[1] < 75   # ページの座標（ポイント）
    assert not title.low_confidence


@needs_models
def test_read_page_vertical_is_low_confidence():
    doc = pymupdf.open()
    page = _image_page(doc, [((520, 120), "縦書きの文字", 12, -90), ((72, 80), "通知書", 20)])
    vert = [ln for ln in ocr.read_page(page, top_ratio=0.3) if ln.vertical]
    assert vert and all(ln.low_confidence for ln in vert)


@needs_models
def test_read_rotated_page_uses_visual_top():
    doc = pymupdf.open()
    page = _image_page(doc, [((150, 90), "請求書", 24)], rotate_page=90)
    assert [ln.text for ln in ocr.read_page(page, top_ratio=0.3)] == ["請求書"]


def test_telemetry_disabled_before_onnxruntime_loads():
    """onnxruntime の公式版はテレメトリが既定でオン。読み込まれる前に止めている。"""
    import os
    from pathlib import Path
    assert os.environ.get("ORT_DISABLE_TELEMETRY") == "1"     # core/ocr.py を読み込んだ時点で設定済み
    entry = (Path(__file__).resolve().parents[1] / "packaging" / "entry.py").read_text(encoding="utf-8")
    assert entry.index('os.environ["ORT_DISABLE_TELEMETRY"] = "1"') < entry.index("from ltl_prep")
    src = Path(ocr.__file__).read_text(encoding="utf-8")
    assert src.index('os.environ["ORT_DISABLE_TELEMETRY"]') < src.index("import onnxruntime")
    assert "disable_telemetry_events()" in src


@needs_models
def test_ocr_makes_no_network_connection(monkeypatch):
    import socket
    calls = []
    monkeypatch.setattr(socket.socket, "connect", lambda *a, **k: calls.append(a))
    doc = pymupdf.open()
    ocr._engine = None   # 読み込み直して、モデルの読み込みも含めて確かめる
    ocr.read_page(_image_page(doc, [((72, 80), "通知書", 20)]), top_ratio=0.3)
    assert calls == []


def test_projection_skew_straightens_tilted_scan():
    """傾いた行がつながるスキャンでも、濃さの分布から傾きを推し、その角度で描き直すとまっすぐになる。"""
    src = pymupdf.open()
    p = src.new_page(width=400, height=500)
    for i in range(12):
        p.draw_rect(pymupdf.Rect(40, 60 + i * 30, 360, 72 + i * 30), color=(0, 0, 0), fill=(0, 0, 0))
    pix = p.get_pixmap(matrix=pymupdf.Matrix(2, 2).prerotate(4))
    scan = pymupdf.open()
    sp = scan.new_page(width=pix.width / 2, height=pix.height / 2)
    sp.insert_image(sp.rect, pixmap=pix)
    img, _ = ocr._render_full(sp, sp.rect, 2)
    a = ocr.projection_skew(img)
    assert 3 <= abs(a) <= 5
    fixed, _ = ocr._render_full(sp, sp.rect, 2, a)
    assert abs(ocr.projection_skew(fixed)) <= 0.5
    straight, _ = ocr._render_full(p, p.rect, 2)
    assert abs(ocr.projection_skew(straight)) <= 0.25
