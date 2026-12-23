"""PDFを開いて、扱えるものか確かめる（全機能で共通）。文面は利用者に見せてよいものだけ。"""
from __future__ import annotations

import os
from pathlib import Path

import pymupdf


def existing_file(src: str | os.PathLike) -> Path:
    """フルパスにして返す。ファイルがなければ ValueError。"""
    p = Path(src).resolve()
    if not p.is_file():
        raise ValueError(f"ファイルが見つかりません: {p}")
    return p


def _checked(doc: pymupdf.Document, cannot: str) -> pymupdf.Document:
    if doc.needs_pass or doc.is_encrypted:
        doc.close()
        raise ValueError(f"パスワードで保護されたPDFのため{cannot}。")
    if doc.page_count < 1:
        doc.close()
        raise ValueError("ページがないPDFです。")
    return doc


def open_checked(src: str | os.PathLike, cannot: str = "処理できません") -> pymupdf.Document:
    """PDFを開く。パスワード付き・ページなしは ValueError（cannot は断る文の末尾）。

    PDFとして読めないときは PyMuPDF の例外がそのまま出る。
    """
    return _checked(pymupdf.open(str(src)), cannot)


def open_or_explain(src: str | os.PathLike) -> pymupdf.Document:
    """open_checked と同じ。ただし、PDFとして読めないときも、ファイル名を入れた ValueError にする。"""
    try:
        doc = pymupdf.open(str(src))
    except Exception as exc:  # PyMuPDF の読み込み失敗
        raise ValueError(f"PDFとして読み込めませんでした: {Path(src).name}") from exc
    return _checked(doc, "処理できません")
