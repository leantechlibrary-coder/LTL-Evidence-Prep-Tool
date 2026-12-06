"""合成フィクスチャ。PyQt は使わず core だけを叩く。"""
import pymupdf
import pytest


def make_pdf(path, pages=1, text=None):
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=595, height=842)
        if text:
            page.insert_text((72, 72), f"{text} p{i + 1}")
    doc.save(str(path))
    doc.close()


@pytest.fixture
def rename_dir(tmp_path):
    """号証フォルダ＋貼り付けテンプレ（号証[Tab]標目）。"""
    d = tmp_path / "rename_src"
    d.mkdir()
    for nm in ("甲1号証.pdf", "甲2号証.pdf", "乙A1号証.pdf"):
        make_pdf(d / nm)
    template = "号証\t標目\n甲1\t請求書\n甲2\t領収書\n乙A1\t契約書\n"
    return d, template


@pytest.fixture
def branch_dir(tmp_path):
    """枝番束（番号付与の出力を模した 甲001-1 / 甲001-2）。"""
    d = tmp_path / "branch_src"
    d.mkdir()
    make_pdf(d / "甲001-1.pdf")
    make_pdf(d / "甲001-2.pdf")
    return d
