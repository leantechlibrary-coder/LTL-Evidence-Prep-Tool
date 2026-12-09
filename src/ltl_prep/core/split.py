"""PDF分割：1つのPDF（スキャンした束など）を、指定したページの手前で区切って複数のPDFにする。
（移植元: LTL-PDF-Splitter-Tool pdf_splitter.py の split_pdf から処理だけを切り出したもの）

区切り方: 「新しいファイルの先頭にするページ」の番号（0始まり）を指定する。
  例）全10ページで [3, 7] → 1〜3ページ／4〜7ページ／8〜10ページ の3ファイル。
  先頭ページ（0）を指定しても意味は変わらない（無視する）。

出力: 元PDFと同じフォルダに作業フォルダ「元ファイル名_書証準備」を作り、その中の「1_分割」に
「元ファイル名_001.pdf」「元ファイル名_002.pdf」… を書く。元PDFは変更しない。上書きしない。
墨消しの出力（作業フォルダの 0_墨消し の中のPDF）を分けるときは、同じ作業フォルダの「1_分割」に書く。
番号付与以降の画面は、この作業フォルダの中に 2_番号付・3_証拠説明書・4_提出用 を作る。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pymupdf

from ltl_prep.core import pagebox, safepath



@dataclass(frozen=True)
class SplitResult:
    output_dir: str
    files: list[str]                 # 出力したファイル名（順番どおり）
    ranges: list[tuple[int, int]]    # 各ファイルのページ範囲（0始まり・両端含む）


def compute_ranges(page_count: int, split_starts) -> list[tuple[int, int]]:
    """区切り位置からページ範囲の一覧を作る。

    split_starts: 新しいファイルの先頭にするページ番号（0始まり）。順不同・重複可。
    範囲外の番号や整数でない値があれば ValueError（黙って捨てない）。
    """
    if page_count < 1:
        raise ValueError("ページがないPDFです。")
    starts: set[int] = set()
    for s in split_starts:
        if isinstance(s, bool) or not isinstance(s, int):
            raise ValueError(f"区切り位置が整数ではありません: {s!r}")
        if not 0 <= s < page_count:
            raise ValueError(f"区切り位置がページの範囲外です: {s + 1}ページ目（全{page_count}ページ）")
        starts.add(s)
    starts.discard(0)
    bounds = [0, *sorted(starts), page_count]
    return [(bounds[i], bounds[i + 1] - 1) for i in range(len(bounds) - 1)]


def output_name(stem: str, index: int) -> str:
    """出力ファイル名。index は1始まり。"""
    return f"{stem}_{index:03d}.pdf"


def split_pdf(src: str, split_starts, work_dir: str | None = None) -> SplitResult:
    """src を区切り位置で分割し、新しいフォルダへ書き出す。

    work_dir（証拠一覧の作業フォルダ）を渡すと、その中の 1_分割 に書く。同じ名前がすでにあれば
    全件の名前がそろって空いている版（「束_2_001.pdf」…）を使う（上書きしない）。

    パスワード付きPDF・ページのないPDFは ValueError。途中で失敗した場合は例外を投げる
    （それまでに書いたファイルは出力フォルダに残るが、元PDFには触れていない）。
    """
    src_p = Path(src).resolve()
    if not src_p.is_file():
        raise ValueError(f"ファイルが見つかりません: {src_p}")
    stem = safepath.sanitize_component(src_p.stem) or "分割"

    with pymupdf.open(str(src_p)) as doc:
        if doc.needs_pass or doc.is_encrypted:
            raise ValueError("パスワードで保護されたPDFのため処理できません。")
        ranges = compute_ranges(doc.page_count, split_starts)

        if work_dir:
            out_dir = safepath.step_dir(work_dir, safepath.STEP_SPLIT)
            for v in range(1, 1000):
                vstem = safepath.version_stem(stem, v)
                if not any((out_dir / output_name(vstem, i)).exists() for i in range(1, len(ranges) + 1)):
                    stem = vstem
                    break
        else:
            if src_p.parent.name.startswith(safepath.STEP_REDACT) and safepath.is_step_folder(src_p.parent):
                ws = src_p.parent.parent    # 墨消しの出力から来たときは、同じ作業フォルダに入れる
            else:
                ws = safepath.make_unique_dir(src_p.parent, stem + safepath.WORKSPACE_SUFFIX)
            out_dir = safepath.make_unique_dir(ws, safepath.STEP_SPLIT)
        files: list[str] = []
        for i, (start, end) in enumerate(ranges, 1):
            name = output_name(stem, i)
            dest = safepath.safe_output_path(out_dir, name)
            part = pymupdf.open()
            try:
                part.insert_pdf(doc, from_page=start, to_page=end)
                safepath.save_pdf_new(part, dest, garbage=3, deflate=True)
            finally:
                part.close()
            files.append(name)

    return SplitResult(output_dir=str(out_dir), files=files, ranges=ranges)


# --- 画面用：ページの情報と縮小画像 --------------------------------------------

MAX_THUMB_WIDTH = 600   # 縮小画像の幅の上限（画素）。画面側の指定がおかしくても大きくしすぎない
MAX_PREVIEW_WIDTH = 1200   # 1ページだけ描くプレビューの上限（高解像度の画面で拡大して読むため）


def _open_checked(src_p: Path):
    doc = pymupdf.open(str(src_p))
    if doc.needs_pass or doc.is_encrypted:
        doc.close()
        raise ValueError("パスワードで保護されたPDFのため処理できません。")
    if doc.page_count < 1:
        doc.close()
        raise ValueError("ページがないPDFです。")
    return doc


def inspect_pdf(src: str) -> list[tuple[float, float]]:
    """各ページの幅と高さ（ポイント）を返す。読めないPDFは ValueError。

    画面で縮小画像を描く前に、ページ数と縦横比を知るために使う。
    """
    src_p = Path(src).resolve()
    if not src_p.is_file():
        raise ValueError(f"ファイルが見つかりません: {src_p}")
    try:
        doc = _open_checked(src_p)
    except ValueError:
        raise   # パスワード付き・0ページ（文面はそのまま出す）
    except Exception as exc:  # PyMuPDF の読み込み失敗
        raise ValueError(f"PDFとして読み込めませんでした: {src_p.name}") from exc
    with doc:
        return [(p.rect.width, p.rect.height) for p in doc]


def render_page(src: str, index: int, width: int) -> tuple[int, int, int, int, bytes]:
    """1ページだけ縮小画像にする（証拠説明書の画面のプレビュー用）。

    返す値: (全ページ数, 幅, 高さ, 1行のバイト数, RGBの画素バイト列)
    index は0始まり。範囲外・読めないPDFは ValueError。
    """
    width = max(16, min(int(width), MAX_PREVIEW_WIDTH))
    src_p = Path(src).resolve()
    if not src_p.is_file():
        raise ValueError(f"ファイルが見つかりません: {src_p}")
    try:
        doc = _open_checked(src_p)
    except ValueError:
        raise
    except Exception as exc:  # PyMuPDF の読み込み失敗
        raise ValueError(f"PDFとして読み込めませんでした: {src_p.name}") from exc
    with doc:
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < doc.page_count:
            raise ValueError(f"ページの範囲外です: {index!r}（全{doc.page_count}ページ）")
        page = doc[index]
        zoom = pagebox.view_zoom(page.rect, width)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False, colorspace=pymupdf.csRGB)
        return doc.page_count, pix.width, pix.height, pix.stride, bytes(pix.samples)


def iter_thumbnails(src: str, width: int, should_stop=lambda: False):
    """各ページの縮小画像を順に返す。

    返す値: (ページ番号0始まり, 幅, 高さ, 1行のバイト数, RGBの画素バイト列)
    should_stop() が True を返したら途中でやめる（別のPDFを選び直したときなど）。
    """
    width = max(16, min(int(width), MAX_THUMB_WIDTH))
    src_p = Path(src).resolve()
    with _open_checked(src_p) as doc:
        for i, page in enumerate(doc):
            if should_stop():
                return
            # 縮小表示は全ページ分を持つので、1ページは幅の2倍の高さ相当までに抑える
            zoom = pagebox.view_zoom(page.rect, width, max_pixels=width * width * 2)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False,
                                  colorspace=pymupdf.csRGB)
            yield i, pix.width, pix.height, pix.stride, bytes(pix.samples)
