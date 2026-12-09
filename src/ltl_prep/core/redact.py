"""墨消し：PDFの指定した範囲を黒く塗り、その下の文字・画像・図形を消す（PDF分割の前段階）。

消し方（2重にする）:
  1. PyMuPDF の墨消し（apply_redactions）で、範囲にかかる文字・画像の画素・図形を中身ごと消す。
  2. 墨消しのあるページは、そのページを画像にして置き換える（範囲は画像の上でも黒く塗る）。
     文字層・注釈・フォームなど、1で消し切れないものが残る余地をなくすため。
     墨消しのないページは元のまま（文字も画質もそのまま）。
書き出した後に、墨消ししたページから文字を取り出せないこと・範囲が黒いことを確かめ、
合わなければ書き出さずにエラーにする。

座標: 画面に表示した向き（回転を反映した向き）のページ上の位置を、ポイント（1/72インチ）で持つ。
  左上が (0, 0)。page.rect と同じ座標で、get_pixmap の画像の画素位置をズーム率で割ったものに当たる。

出力: 元PDFと同じフォルダに作業フォルダ「元ファイル名_書証準備」を作り、その中の「0_墨消し」に
「元ファイル名_墨消し.pdf」を書く。続けてPDF分割をすると、同じ作業フォルダの「1_分割」に書く。元PDFは変更しない。上書きしない。
しおり・メタデータ（作成者など）・添付ファイルは引き継がない（名前などが入っていることがあるため）。
墨消ししないページも、注釈とフォームは見た目のとおり中身に焼き込み、注釈としては残さない。
メモ注釈・ファイル添付・音声・動画の注釈は、見た目が小さなアイコンでも中身（メモの文・添付したファイル）を
持つので、焼き込む前に消す。ページのメタデータ（/Metadata・/PieceInfo）と動作（/AA）も消す。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from ltl_prep.core import pagebox, safepath

OUTPUT_SUFFIX = "_墨消し"
RASTER_DPI = 300          # 墨消ししたページを画像にするときの解像度（裁判所提出に足りる細かさ）
JPEG_QUALITY = 90
MIN_BOX_PT = 1.0          # これより細い・低い範囲は受け付けない（誤クリック）
DARK_LIMIT = 40           # 確認：範囲の内側の画素がこの値以下（0〜255）なら黒とみなす
BLACK = (0, 0, 0)
# 見た目はアイコンだけで、中身（メモの文・添付ファイル・音声・動画）を持つ注釈。焼き込まずに消す
HIDDEN_ANNOT_TYPES = frozenset({
    pymupdf.PDF_ANNOT_TEXT, pymupdf.PDF_ANNOT_POPUP, pymupdf.PDF_ANNOT_FILE_ATTACHMENT,
    pymupdf.PDF_ANNOT_SOUND, pymupdf.PDF_ANNOT_MOVIE, pymupdf.PDF_ANNOT_RICH_MEDIA,
})
PAGE_KEYS_TO_DROP = ("Metadata", "PieceInfo", "AA")


@dataclass(frozen=True)
class Box:
    """墨消しする範囲。page は0始まり。座標は表示の向きのポイント。"""
    page: int
    x0: float
    y0: float
    x1: float
    y1: float

    def rect(self) -> pymupdf.Rect:
        return pymupdf.Rect(self.x0, self.y0, self.x1, self.y1)


@dataclass(frozen=True)
class RedactResult:
    output_dir: str
    output_file: str            # 出力したPDFのフルパス
    pages: list[int]            # 墨消ししたページ（0始まり）
    box_count: int


class RedactionCheckError(RuntimeError):
    """書き出す前の確認で、消し残しの疑いが見つかった。"""


def output_name(stem: str) -> str:
    return f"{stem}{OUTPUT_SUFFIX}.pdf"


def normalize_boxes(boxes, page_rects: list[pymupdf.Rect]) -> dict[int, list[pymupdf.Rect]]:
    """範囲を検証し、ページの内側に収めて、ページごとにまとめる。

    ページ番号が範囲外・座標が数でない・ページの外にしかない・細すぎる、のどれかがあれば ValueError
    （黙って捨てない。消したつもりの範囲が消えていない、を起こさないため）。
    """
    by_page: dict[int, list[pymupdf.Rect]] = {}
    for b in boxes:
        if not isinstance(b, Box):
            raise ValueError(f"墨消しの範囲の形式が正しくありません: {b!r}")
        if isinstance(b.page, bool) or not isinstance(b.page, int) or not 0 <= b.page < len(page_rects):
            raise ValueError(f"墨消しの範囲のページがPDFにありません: {b.page!r}")
        coords = (b.x0, b.y0, b.x1, b.y1)
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in coords):
            raise ValueError(f"{b.page + 1}ページ目の墨消しの範囲の座標が正しくありません。")
        r = pymupdf.Rect(min(b.x0, b.x1), min(b.y0, b.y1), max(b.x0, b.x1), max(b.y0, b.y1))
        r = r & page_rects[b.page]
        if r.is_empty or r.width < MIN_BOX_PT or r.height < MIN_BOX_PT:
            raise ValueError(f"{b.page + 1}ページ目の墨消しの範囲が小さすぎるか、ページの外にあります。")
        by_page.setdefault(b.page, []).append(r)
    if not by_page:
        raise ValueError("墨消しの範囲がありません。")
    return by_page


def _open_checked(src_p: Path) -> pymupdf.Document:
    try:
        doc = pymupdf.open(str(src_p))
    except Exception as exc:  # PyMuPDF の読み込み失敗
        raise ValueError(f"PDFとして読み込めませんでした: {src_p.name}") from exc
    if doc.needs_pass or doc.is_encrypted:
        doc.close()
        raise ValueError("パスワードで保護されたPDFのため処理できません。")
    if doc.page_count < 1:
        doc.close()
        raise ValueError("ページがないPDFです。")
    return doc


def _raster_page(page: pymupdf.Page, rects: list[pymupdf.Rect]) -> bytes:
    """墨消し済みのページを画像にし、範囲を画像の上でも黒く塗って JPEG にする。"""
    zoom = RASTER_DPI / 72.0
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False,
                          colorspace=pymupdf.csRGB, annots=True)
    for r in rects:
        ir = pymupdf.IRect(math.floor(r.x0 * zoom), math.floor(r.y0 * zoom),
                           math.ceil(r.x1 * zoom), math.ceil(r.y1 * zoom)) & pix.irect
        if not ir.is_empty:
            pix.set_rect(ir, BLACK)
    return pix.tobytes("jpeg", jpg_quality=JPEG_QUALITY)


def build_redacted(doc: pymupdf.Document, by_page: dict[int, list[pymupdf.Rect]]) -> bytes:
    """墨消ししたPDFを作ってバイト列で返す。doc（開いた元PDF）は中で書き換わるので、使い捨てにすること。"""
    for no, rects in by_page.items():
        page = doc[no]
        derot = page.derotation_matrix
        for r in rects:
            page.add_redact_annot(r * derot, fill=BLACK)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                              text=pymupdf.PDF_REDACT_TEXT_REMOVE)

    _drop_hidden_annots(doc)
    doc.bake(annots=True, widgets=True)   # 残る注釈・フォームは見た目のとおり中身にする

    out = pymupdf.open()
    try:
        for page in doc:
            no = page.number
            if no in by_page:
                img = _raster_page(page, by_page[no])
                newp = out.new_page(width=page.rect.width, height=page.rect.height)
                newp.insert_image(newp.rect, stream=img)
            else:
                out.insert_pdf(doc, from_page=no, to_page=no, links=False, annots=False)
        for page in out:
            for key in PAGE_KEYS_TO_DROP:
                out.xref_set_key(page.xref, key, "null")
        out.set_metadata({})
        out.del_xml_metadata()
        return out.tobytes(garbage=4, deflate=True, clean=True)
    finally:
        out.close()


def _drop_hidden_annots(doc: pymupdf.Document) -> None:
    for page in doc:
        hidden = [a for a in page.annots() if a.type[0] in HIDDEN_ANNOT_TYPES]
        for a in hidden:
            page.delete_annot(a)


def verify_redacted(data: bytes, by_page: dict[int, list[pymupdf.Rect]], page_count: int) -> None:
    """書き出す前の確認。消し残しの疑いがあれば RedactionCheckError。"""
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if doc.page_count != page_count:
            raise RedactionCheckError("ページ数が元のPDFと合いません。")
        if doc.embfile_count():
            raise RedactionCheckError("添付ファイルが残っています。")
        for page in doc:
            if page.first_annot is not None or page.first_widget is not None:
                raise RedactionCheckError(f"{page.number + 1}ページ目に注釈・フォームが残っています。")
            if any(doc.xref_get_key(page.xref, k)[0] != "null" for k in PAGE_KEYS_TO_DROP):
                raise RedactionCheckError(f"{page.number + 1}ページ目にメタデータが残っています。")
        for no, rects in by_page.items():
            page = doc[no]
            where = f"{no + 1}ページ目"
            if page.get_text("text").strip():
                raise RedactionCheckError(f"{where}から文字を取り出せます。")
            if page.get_fonts() or list(page.annots()) or list(page.widgets()) or page.get_links():
                raise RedactionCheckError(f"{where}に文字・注釈・フォームが残っています。")
            if len(page.get_images()) != 1:
                raise RedactionCheckError(f"{where}が1枚の画像になっていません。")
            pix = page.get_pixmap(matrix=pymupdf.Matrix(1, 1), alpha=False, colorspace=pymupdf.csGRAY)
            samples, stride = pix.samples, pix.stride
            for r in rects:
                # 縁はJPEGのにじみがあるので、内側だけを見る
                ir = pymupdf.IRect(math.ceil(r.x0) + 1, math.ceil(r.y0) + 1,
                                   math.floor(r.x1) - 1, math.floor(r.y1) - 1) & pix.irect
                if ir.is_empty:
                    continue
                for y in range(ir.y0, ir.y1):
                    row = samples[y * stride + ir.x0: y * stride + ir.x1]
                    if max(row) > DARK_LIMIT:
                        raise RedactionCheckError(f"{where}の墨消しの範囲が黒く塗られていません。")


def redact_pdf(src: str, boxes, work_dir: str | None = None) -> RedactResult:
    """src の指定範囲を墨消しして、新しいフォルダへ書き出す。

    work_dir（証拠一覧の作業フォルダ）を渡すと、その中の 0_墨消し に新しい名前で書く
    （同じ作業の2回目以降は「…_墨消し_2.pdf」）。渡さなければ src の隣に作業フォルダを作る。

    範囲がおかしい・パスワード付き・読めないPDFは ValueError。
    書き出し前の確認に通らなければ RedactionCheckError（出力フォルダは作らない）。
    """
    src_p = Path(src).resolve()
    if not src_p.is_file():
        raise ValueError(f"ファイルが見つかりません: {src_p}")
    stem = safepath.sanitize_component(src_p.stem) or "墨消し"

    with _open_checked(src_p) as doc:
        page_count = doc.page_count
        by_page = normalize_boxes(list(boxes), [p.rect for p in doc])
        data = build_redacted(doc, by_page)   # doc はメモリ上で書き換わるだけ。元ファイルは保存しない
    verify_redacted(data, by_page, page_count)

    if work_dir:
        out_dir = safepath.step_dir(work_dir, safepath.STEP_REDACT)
        dest = safepath.versioned_path(out_dir, Path(output_name(stem)).stem)
    else:
        ws = safepath.make_unique_dir(src_p.parent, stem + safepath.WORKSPACE_SUFFIX)
        out_dir = safepath.make_unique_dir(ws, safepath.STEP_REDACT)
        dest = safepath.safe_output_path(out_dir, output_name(stem))
    with safepath.open_new(dest) as f:
        f.write(data)
    return RedactResult(output_dir=str(out_dir), output_file=str(dest), pages=sorted(by_page),
                        box_count=sum(len(v) for v in by_page.values()))


# --- 画面用：1ページを大きく描く ------------------------------------------------

MAX_VIEW_WIDTH = 3200   # 画面に出す画像の幅の上限（画素）。拡大して細部を読むため（A4 を約400%まで）


def render_page(src: str, page_no: int, width: int) -> tuple[int, int, int, bytes]:
    """1ページを表示の向きで描く。戻り値: (幅, 高さ, 1行のバイト数, RGBの画素バイト列)。"""
    width = max(16, min(int(width), MAX_VIEW_WIDTH))
    with _open_checked(Path(src).resolve()) as doc:
        if not 0 <= page_no < doc.page_count:
            raise ValueError(f"ページがありません: {page_no + 1}")
        page = doc[page_no]
        zoom = pagebox.view_zoom(page.rect, width)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False, colorspace=pymupdf.csRGB)
        return pix.width, pix.height, pix.stride, bytes(pix.samples)
