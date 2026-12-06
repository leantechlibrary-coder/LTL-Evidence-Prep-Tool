"""PDF分割：1つのPDF（スキャンした束など）を、指定したページの手前で区切って複数のPDFにする。
（移植元: LTL-PDF-Splitter-Tool pdf_splitter.py の split_pdf から処理だけを切り出したもの）

区切り方: 「新しいファイルの先頭にするページ」の番号（0始まり）を指定する。
  例）全10ページで [3, 7] → 1〜3ページ／4〜7ページ／8〜10ページ の3ファイル。
  先頭ページ（0）を指定しても意味は変わらない（無視する）。

出力: 元PDFと同じフォルダに「元ファイル名_分割」という新しいフォルダを作り、
「元ファイル名_001.pdf」「元ファイル名_002.pdf」… を書く。元PDFは変更しない。上書きしない。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pymupdf

from ltl_prep.core import safepath

OUTPUT_SUFFIX = "_分割"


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


def split_pdf(src: str, split_starts) -> SplitResult:
    """src を区切り位置で分割し、新しいフォルダへ書き出す。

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

        out_dir = safepath.make_unique_dir(src_p.parent, stem + OUTPUT_SUFFIX)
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
