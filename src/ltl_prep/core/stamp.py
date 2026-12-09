"""
証拠番号付与：各PDFの1ページ目の表示上の右上に「甲001」等を刻印する。
（移植元: LTL-Evidence-Marker-Tool stamp_core.py）

本モジュールは PyMuPDF のみに依存し、ネットワークにも AI にも出ない。原本は読むだけで、
書き込みは「元フォルダ名_番号付」という新しいフォルダの新ファイルに限る（上書きしない）。
分割の出力（作業フォルダの 1_分割）から来たときは、同じ作業フォルダの「2_番号付」に書く。

公開関数:
  stamp_evidence_number(page, text, font_size, font_color, ...) … 表示上の右上へ正立刻印
  verify_stamp(page, stamp_text, font_size, ...)               … 刻印の実在を位置検証
  parse_mints_number(name)                                     … ファイル名→(prefix, main, branch)
  validate_prefix(prefix)                                      … 自動採番の接頭辞を検証・正規化
  plan_stamps(folder, ...)                                     … フォルダ全PDFの刻印計画（読み取り専用）
  stamp_one(src, dst, stamp_text, ...)                         … 1ファイルを刻印して新規保存＋検証
  execute_stamps(plan, folder, ...)                            … 計画どおり一式を出力
  list_pdfs(folder)                                            … フォルダ直下のPDF（自然順）
  number_in_order(branch_flags, start)                         … 並び順と枝番の印から採番（画面用）
  build_order_plan(entries, prefix, start, style)              … 画面の並びから刻印計画を作る

刻印フォントは同梱の LTL Evidence Sans（サブセット埋め込み）。フォントが見つからない環境や
収録外の文字を含むテキストでは PyMuPDF 内蔵の "japan" フォントへ自動で切り替える。
"""

from __future__ import annotations

import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import List, Tuple, Optional

import pymupdf  # PyMuPDF

from ltl_prep.core import pagebox, safepath
from ltl_prep.core.kosho import normalize_alnum, parse_kosho


# ---------------------------------------------------------------------------
# 刻印フォント（LTL Evidence Sans — サブセットTTFの埋め込み）
#
# 同梱の fonts/LTL-Evidence-Sans.ttf（Noto Sans CJK JP を証拠番号用145グリフへ
# サブセットしたもの・OFL-1.1）を刻印に使い、出力PDFへサブセット埋め込みする。
# これにより閲覧環境のフォント有無に依存せず番号の見た目が固定される。
#
# フォールバック設計（フォント非同梱の配布を想定）:
#   - フォントファイルが見つからない → 従来の内蔵 "japan"（非埋め込み）で刻印
#   - 刻印テキストにサブセット外のグリフが含まれる（カスタム種別等）→ 同上
# 刻印（stamp_evidence_number）と検証（verify_stamp）は必ず同じ解決結果・同じ
# 幅計算を使うこと。ずれると位置検証の予定矩形が狂う。
# ---------------------------------------------------------------------------

_FONT_FILENAME = "LTL-Evidence-Sans.ttf"
_FONT_PDFNAME = "LTLEvidenceSans"   # insert_text に渡すPDF内部リソース名（空白不可）
_FALLBACK_FONTNAME = "japan"        # PyMuPDF 内蔵CJK（従来動作・非埋め込み）


def _find_font_file() -> Optional[str]:
    """同梱フォントの実ファイルを探す。見つからなければ None（＝フォールバック）。

    探索順:
      1. フリーズ後（PyInstaller）: exe と同階層の fonts/（MSIX の stage 構成）
      2. フリーズ後: sys._MEIPASS 配下の fonts/（--add-data で入れた場合の保険）
      3. 開発時: パッケージ（ltl_prep）直下の fonts/
    """
    candidates: List[Path] = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).parent / "fonts" / _FONT_FILENAME)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "fonts" / _FONT_FILENAME)
    candidates.append(Path(__file__).resolve().parent.parent / "fonts" / _FONT_FILENAME)
    for c in candidates:
        if c.is_file():
            return str(c)
    return None


@lru_cache(maxsize=1)
def _load_font():
    """(fontfile, pymupdf.Font) を返す。同梱フォントが使えなければ (None, None)。

    lru_cache で1回だけ読み、以後はメモリ上の Font を使い回す（幅計算・被覆判定用）。
    読み込み失敗（破損等）もフォールバック扱いにして刻印自体は止めない。
    """
    path = _find_font_file()
    if path is None:
        return None, None
    try:
        return path, pymupdf.Font(fontfile=path)
    except Exception:
        return None, None


def resolve_stamp_font(text: str):
    """刻印テキストに対する (fontname, fontfile, Font|None) を解決する。

    同梱フォントが在り、かつ text の全文字にグリフがある場合のみ LTL Evidence Sans。
    それ以外（フォント非同梱の配布／サブセット外グリフを含むカスタム種別等）は
    内蔵 "japan" へフォールバックする（fontfile=None＝非埋め込み・従来動作）。
    """
    fontfile, font = _load_font()
    if font is not None and all(font.has_glyph(ord(ch)) for ch in text):
        return _FONT_PDFNAME, fontfile, font
    return _FALLBACK_FONTNAME, None, None


def stamp_text_length(text: str, font_size: float) -> float:
    """resolve_stamp_font と同じ解決でテキスト幅を返す（刻印・検証の共通計算）。"""
    _, _, font = resolve_stamp_font(text)
    if font is not None:
        return font.text_length(text, fontsize=font_size)
    return pymupdf.get_text_length(text, fontname=_FALLBACK_FONTNAME, fontsize=font_size)


def subset_embedded_fonts(doc) -> bool:
    """埋め込みフォントを実使用グリフのみへ再サブセットする（保存直前に呼ぶ）。

    LTL Evidence Sans（145グリフ・約80KB）をそのまま埋め込むと出力が1ファイル
    約80KB増えるため、Document.subset_fonts() で刻印に使った数グリフだけに削る
    （約80KB増 → 約8KB増。ToUnicode は維持されるので検索・位置検証は通る）。
    fontTools が無い環境や失敗時は何もせず False を返す
    ——フル埋め込みのまま保存されるだけで、出力の正しさには影響しない。
    """
    try:
        doc.subset_fonts()
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 刻印本体（マージン既定値は両関数で一致させること）
# ---------------------------------------------------------------------------

def stamp_evidence_number(page, text, font_size, font_color,
                          right_margin: float = 25, top_margin: float = 14):
    """証拠番号をページ「表示上」の右上に、正立・横書きで刻印する。

    insert_text は座標点を「回転前(mediabox)座標系」で解釈し、rotate 引数はその
    座標系に対する文字の向きを指定する。/Rotate を持つページ（横長mediabox +
    /Rotate 270 で縦に立てたスキャナPDF等）に表示上の右上座標をそのまま渡すと
    位置も向きもずれるため、表示座標で目標点を求め、derotation_matrix で回転前
    座標へ変換した点を挿入位置とし、rotate=page.rotation で表示上に正立させる。
    ベースライン y はフォントサイズに連動させ、大きい文字でも上端で切れないように
    する（top_margin=14・font_size=16 のとき従来どおり 30）。
    """
    fontname, fontfile, _ = resolve_stamp_font(text)
    tw = stamp_text_length(text, font_size)
    baseline_y = top_margin + font_size
    disp_point = pymupdf.Point(page.rect.width - right_margin - tw, baseline_y)
    insert_point = disp_point * page.derotation_matrix
    page.insert_text(
        insert_point,
        text,
        fontsize=font_size,
        color=font_color,
        fontname=fontname,
        fontfile=fontfile,
        rotate=page.rotation,
    )


def _expected_stamp_rect(page, stamp_text, font_size, right_margin, top_margin):
    """刻印が入るはずの範囲（表示座標）。stamp_evidence_number と同じ計算に余白を足す。"""
    tw = stamp_text_length(stamp_text, font_size)  # 刻印と同一のフォント解決・幅計算
    return pymupdf.Rect(
        page.rect.width - right_margin - tw, top_margin,
        page.rect.width - right_margin, top_margin + font_size
    ) + (-5, -5, 5, 5)


def verify_stamp(page, stamp_text, font_size,
                 right_margin: float = 25, top_margin: float = 14) -> bool:
    """刻印後のページについて「表示上の右上」に証拠番号が見える形で描かれているかを検証する。

    ページ全体の文字検索（search_for）には頼らない。OCR済みのスキャンPDFでは、見えない文字層
    （横幅の伸縮が極端・字形のないフォント等）に引きずられて、MuPDF の検索が正しく描かれた
    刻印を見落とすことがある（2026-12-08、Opuさんの墨消し済みPDF「交通事故証明書」で発生）。
    代わりに、ページに実際に描かれた文字の記録（get_texttrace）を見る:
      - 見えない文字（描画モード3＝OCRの透明文字）と、透明度0の文字は数えない
      - 各文字の位置を表示座標へ写し、刻印予定の範囲に入る文字だけを、描かれた順に集める
      - 1つの描画のまとまり（span）の中、または範囲内の文字の並び全体に stamp_text があれば合格
    本文の別の場所にある同じ文字列では合格しない。位置・向きがずれた刻印は不合格になる。
    同番号の打ち直し（新旧が重なる）は、右上に番号があるので合格。
    """
    expected = _expected_stamp_rect(page, stamp_text, font_size, right_margin, top_margin)
    rot = page.rotation_matrix   # 回転前座標 → 表示座標
    try:
        spans = page.get_texttrace()
    except Exception:  # noqa: BLE001 — 読めない中身。検証できないものは不合格
        return False
    all_chars: List[str] = []
    for span in spans:
        if not isinstance(span, dict):
            continue
        if span.get("type") == 3 or not span.get("opacity", 1):   # 見えない文字
            continue
        inside: List[str] = []
        for ch in span.get("chars", ()):
            try:
                uni, bbox = ch[0], pymupdf.Rect(ch[3])
            except Exception:  # noqa: BLE001
                continue
            if uni < 0:
                continue
            r = bbox * rot
            r.normalize()
            c = pymupdf.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)
            if expected.contains(c):
                inside.append(chr(uni))
        if stamp_text in "".join(inside):
            return True
        all_chars.extend(inside)
    return stamp_text in "".join(all_chars)


# ---------------------------------------------------------------------------
# 採番（ファイル名から読む）
#
# 号証の解析はファイル名変換と共通の kosho.parse_kosho に一本化する
# （移植元では別コピーを持ちテストで一致を担保していたが、統合版では共有する）。
# ---------------------------------------------------------------------------

def parse_mints_number(name: str) -> Optional[Tuple[str, int, int]]:
    """ファイル名（または stem）の先頭から mints 号証を読む。

    戻り値は (prefix, main, branch)。prefix は当事者記号込みで大文字化（"甲" / "乙A" 等）、
    branch は 0 が枝番なし、1以上が枝番。読めなければ None。範囲表記（甲001-1~2）は
    採番しない（None＝plan 側で自動採番＋[要確認]へ回す）。標目内のチルダ
    （甲005 …令和5年～6年…）は範囲表記として扱わない。
    """
    k = parse_kosho(Path(name).stem)
    if k is None:
        return None
    return k.seibetsu + k.kigou, k.number, (k.branch or 0)


# 自動採番の接頭辞（疎甲・資料などの独自接頭辞も許す）。出力名に入るので厳しく見る。
#   - Windowsファイル名禁止文字・制御文字 → 拒否
#   - ドット → 拒否（「..」による親フォルダ参照・拡張子偽装の芽を断つ）
#   - 空・10文字超 → 拒否（号証プレフィックスとして非現実的）
_PREFIX_BAD_CHARS = set('\\/:*?"<>|.')
_KOSHO_PREFIX_RE = re.compile(r"^[甲乙丙丁][A-Za-z]?$")


def validate_prefix(prefix: str) -> Optional[str]:
    """接頭辞を正規化して返す。不正なら None。
    甲乙丙丁＋英字の正規形（乙ａ→乙A）は大文字化、それ以外（疎甲/資料等）はそのまま。"""
    pf = normalize_alnum(str(prefix)).strip()
    if not pf or len(pf) > 10:
        return None
    if any(c in _PREFIX_BAD_CHARS or ord(c) < 0x20 or c == "\x7f" for c in pf):
        return None
    return pf.upper() if _KOSHO_PREFIX_RE.match(pf) else pf


def format_stamp_text(prefix: str, main: int, branch: int, style: str = "num3") -> str:
    """採番情報を刻印書式の文字列へ。num3=甲001 / 甲001-2、gou=甲第1号証 / 甲第1号証の2。"""
    if style == "num3":
        base = f"{prefix}{main:03d}"
        return f"{base}-{branch}" if branch else base
    base = f"{prefix}第{main}号証"
    return f"{base}の{branch}" if branch else base


def make_filename(prefix: str, main: int, branch: int) -> str:
    """出力ファイル名（mints命名規則：常に半角三桁・枝番ハイフン。刻印書式に依存しない）。"""
    base = f"{prefix}{main:03d}"
    stem = f"{base}-{branch}" if branch else base
    return f"{stem}.pdf"


def _normalize_rotation(deg) -> Optional[int]:
    """回転指定を 0/90/180/270 へ正規化する。90の倍数でなければ None（不正）。

    負値・360超も許容し剰余で丸める（-90→270、450→90）。set_rotation は
    90の倍数しか受け付けないため、ここで弾いて plan の warning に回す。
    """
    try:
        d = int(deg) % 360
    except (TypeError, ValueError):
        return None
    return d if d in (0, 90, 180, 270) else None


def plan_stamps(folder: str, style: str = "num3",
                prefix_fallback: str = "甲", start_fallback: int = 1,
                rotations: Optional[dict] = None,
                numbers: Optional[dict] = None) -> dict:
    """フォルダ直下の全PDFについて、刻印テキスト・出力名・回転量を決める（書き込みなし）。

    採番の優先順は「numbers（明示）> ファイル名 > 自動」:
      - numbers はファイル名キー → 号証文字列の辞書（例 {"結合スキャン_001.pdf":"甲1の1"}）。
        書面（準備書面／証拠説明書）から読んだ号証を明示割当する窓口で、枝番（甲1の1）も
        指定できる。値は parse_mints_number で解釈する（号証パーサを一本化）。source="explicit"。
      - 明示が無いPDFはファイル名から号証を読む（source="filename"＝文書由来＝grounded）。
      - どちらも読めないPDFは、ソート順で prefix_fallback + start_fallback から連番を振り、
        source="auto" として provenance 上 [要確認] を付す（号証の根拠が文書にない）。

    rotations は横向きスキャンの上向き補正（任意）。キーは元ファイル名でも号証
    （"甲003"）でもよく、両方で引いて該当した方を採用する。値は 0/90/180/270。
    各 plan エントリに解決後の rotate を載せ、execute はこの単一窓口の結果を使う
    （採番・回転の決定を1か所に集約。GUIの generate_evidence_numbers と同じ役割）。

    warnings には「明示号証が読めず自動採番」「号証を読めず自動採番」「出力名が衝突」
    「回転指定が90の倍数でない」「回転/明示指定が該当ファイルなし（キー打ち間違い）」を入れる。
    """
    folder_p = Path(folder)
    pdfs = sorted(folder_p.glob("*.pdf"))
    plan: List[dict] = []
    warnings: List[str] = []
    seen: dict = {}

    rotations = dict(rotations or {})
    used_rot_keys: set = set()
    numbers = dict(numbers or {})
    used_num_keys: set = set()

    auto_main = start_fallback
    n_explicit = 0
    n_filename = 0
    n_auto = 0

    for p in pdfs:
        if p.name in numbers:
            used_num_keys.add(p.name)
            parsed = parse_mints_number(numbers[p.name])
            if parsed:
                prefix, main, branch = parsed
                source = "explicit"
                n_explicit += 1
            else:
                warnings.append(f"明示号証が読めません（自動採番 [要確認]）: {p.name}={numbers[p.name]}")
                prefix, main, branch = prefix_fallback, auto_main, 0
                auto_main += 1
                source = "auto"
                n_auto += 1
        elif parse_mints_number(p.name):
            prefix, main, branch = parse_mints_number(p.name)
            source = "filename"
            n_filename += 1
        else:
            prefix, main, branch = prefix_fallback, auto_main, 0
            auto_main += 1
            source = "auto"
            n_auto += 1
            warnings.append(f"号証を読めませんでした（自動採番 [要確認]）: {p.name}")

        stamp_text = format_stamp_text(prefix, main, branch, style)
        out_name = make_filename(prefix, main, branch)
        if out_name in seen:
            warnings.append(f"出力名が衝突: {out_name}（{seen[out_name]} と {p.name}）")
        else:
            seen[out_name] = p.name

        # 回転指定はファイル名・号証どちらのキーでも引く
        rot_raw = None
        for key in (p.name, stamp_text):
            if key in rotations:
                rot_raw = rotations[key]
                used_rot_keys.add(key)
                break
        rotate = 0
        if rot_raw is not None:
            norm = _normalize_rotation(rot_raw)
            if norm is None:
                warnings.append(f"回転指定が90の倍数でないため無視: {p.name}={rot_raw}")
            else:
                rotate = norm

        entry = {
            "src_name": p.name,
            "src_path": str(p),
            "evidence_number": stamp_text,
            "out_name": out_name,
            "source": source,
            "rotate": rotate,
        }
        if source == "auto":
            entry["flag"] = "[要確認]"
        plan.append(entry)

    # 該当ファイルが無かった回転キー（打ち間違いの検出）
    for key in rotations:
        if key not in used_rot_keys:
            warnings.append(f"回転指定が該当ファイルなし（キー要確認）: {key}")

    # 該当ファイルが無かった明示号証キー（打ち間違いの検出）
    for key in numbers:
        if key not in used_num_keys:
            warnings.append(f"明示号証の指定が該当ファイルなし（キー要確認）: {key}")

    return {
        "plan": plan,
        "counts": {"total": len(pdfs), "explicit": n_explicit,
                   "from_filename": n_filename, "auto": n_auto},
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 刻印実行（1ファイル単位。原本は読むだけ・出力は新ファイル）
# ---------------------------------------------------------------------------

def _flatten_first_page(doc) -> None:
    """1ページ目の中身を、まとめて1つの図（Form XObject）として描き直す（見た目は変えない）。

    中身の描画の状態（座標変換・切り抜き・文字の設定など）が閉じていない・壊れているページでも、
    後から足す刻印がその影響を受けないようにするための、2回目の刻印の前処理。注釈は先に
    中身へ焼き込む（消えないように）。2ページ目以降には触れない。
    """
    page = doc[0]
    if page.first_annot is not None or page.first_widget is not None:
        doc.bake(annots=True, widgets=True)
    src = pymupdf.open()
    try:
        src.insert_pdf(doc, from_page=0, to_page=0)
        src[0].set_rotation(0)            # 回転は描き直した後に元の値へ戻す（両方0にそろえて写す）
        page = doc[0]
        rot = page.rotation
        page.set_rotation(0)
        rect = page.rect
        # 中身は新しい空のストリームに差し替える（元のストリームは他のページと共有されていることがある）
        empty = doc.get_new_xref()
        doc.update_object(empty, "<<>>")
        doc.update_stream(empty, b" ")
        doc.xref_set_key(page.xref, "Contents", f"{empty} 0 R")
        page.show_pdf_page(rect, src, 0, keep_proportion=False)
        page.set_rotation(rot)
    finally:
        src.close()


def _stamped_bytes(src, stamp_text, font_size, font_color, rotate, do_print, flatten) -> bytes:
    with pymupdf.open(src) as doc:
        if doc.needs_pass or doc.is_encrypted:
            raise ValueError("パスワードで保護されたPDFのため処理できません。")
        if doc.page_count == 0:
            raise ValueError("ページがないPDFです。")
        if rotate:
            for pg in doc:
                pg.set_rotation((pg.rotation + rotate) % 360)
        if do_print:
            pagebox.fit_cropbox_to_mediabox(doc, 0)   # はみ出した CropBox だと刻印が用紙の外に入る
            if flatten:
                _flatten_first_page(doc)
            stamp_evidence_number(doc[0], stamp_text, font_size, font_color)
            subset_embedded_fonts(doc)  # 埋め込みフォントを実使用グリフへ削減
        return doc.tobytes()


def stamp_covered(page, stamp_text, font_size) -> bool:
    """刻印の位置に注釈・フォームが重なっているか。注釈は中身の上に描かれるので、
    不透明な注釈（受付印・白い四角・付箋など）があると刻印が隠れる（レビュー H6）。"""
    expected = _expected_stamp_rect(page, stamp_text, font_size, 25, 14)
    rot = page.rotation_matrix
    for a in list(page.annots()) + list(page.widgets()):
        r = pymupdf.Rect(a.rect)
        shown = r * rot
        shown.normalize()
        if r.intersects(expected) or shown.intersects(expected):
            return True
    return False


def _stamp_ok(data: bytes, stamp_text, font_size) -> bool:
    try:
        with pymupdf.open(stream=data, filetype="pdf") as vdoc:
            if stamp_covered(vdoc[0], stamp_text, font_size):
                return False   # 2回目は注釈を中身に焼き込んでから刻印する
            return verify_stamp(vdoc[0], stamp_text, font_size)
    except Exception:  # noqa: BLE001 — 書いたものが読めなければ不合格
        return False


def stamp_one(src: str, dst, stamp_text: str,
              font_size: int = 16, font_color: Tuple[float, float, float] = (1, 0, 0),
              rotate: int = 0, do_print: bool = True) -> None:
    """src の1ページ目に stamp_text を刻印して dst へ新規保存し、刻印を位置検証する。

    rotate（0/90/180/270）が指定されれば、刻印より先に全ページへ一律で焼き込む
    （横向き資料の上向き補正。1ファイル内で縦横混在する証拠には使わない運用）。
    do_print=False なら刻印せず保存のみ（リネーム相当）。dst が既にあれば書かない。
    パスワード付きPDFは扱わない。

    刻印はメモリ上で作って検証し、通ったものだけを書く（不良出力を残さない）。
    1回目の検証に通らなければ、1ページ目の中身を1つの図にまとめて描き直してから
    刻印し直す（_flatten_first_page。中身の描画の状態が壊れたPDFでも押せるように）。
    それでも通らなければ RuntimeError。
    """
    dst = Path(dst)
    data = _stamped_bytes(src, stamp_text, font_size, font_color, rotate, do_print, flatten=False)
    if do_print and not _stamp_ok(data, stamp_text, font_size):
        data = _stamped_bytes(src, stamp_text, font_size, font_color, rotate, do_print, flatten=True)
        if not _stamp_ok(data, stamp_text, font_size):
            raise RuntimeError(
                f"刻印した証拠番号「{stamp_text}」が出力PDFの右上から"
                f"検出できませんでした（押印に失敗した可能性があります）"
            )
    with safepath.open_new(dst) as f:
        f.write(data)


OUTPUT_SUFFIX = "_番号付"


def execute_stamps(plan: List[dict], folder: str, font_size: int = 16,
                   font_color: Tuple[float, float, float] = (1, 0, 0),
                   do_print: bool = True, progress=None, out_dir: Optional[str] = None) -> dict:
    """plan_stamps / build_order_plan の plan どおりに一式を「元フォルダ名_番号付」へ出力する。

    1件の失敗では止めない。戻り値: {"output_dir", "files", "failed"}。
    progress(済み件数, 全件数) を渡すと1件ごとに呼ぶ。
    out_dir（新しく作った空のフォルダ）を渡すと、そこへ書く（証拠一覧の作業フォルダの 2_番号付）。
    """
    out_dir = Path(out_dir) if out_dir else safepath.make_output_dir(folder, OUTPUT_SUFFIX, safepath.STEP_STAMP)
    files: List[str] = []
    failed: List[dict] = []
    total = len(plan)
    name_count: dict = {}
    for e in plan:
        k = e["out_name"].casefold()
        name_count[k] = name_count.get(k, 0) + 1
    for i, e in enumerate(plan):
        if progress is not None:
            progress(i, total)
        if name_count[e["out_name"].casefold()] > 1:
            # 同じ号証になるファイルが2つ以上 → どれを使うか黙って決めない（どれも書かない）
            failed.append({"src": e["src_name"],
                           "error": f"同じ号証（{e['out_name']}）になるファイルが複数あるため書き出しません"})
            continue
        try:
            dst = safepath.safe_output_path(out_dir, e["out_name"])
            stamp_one(e["src_path"], dst, e["evidence_number"],
                      font_size, font_color, e["rotate"], do_print)
            files.append(e["out_name"])
        except Exception as ex:  # noqa: BLE001 - 1件失敗で全体を止めない
            failed.append({"src": e["src_name"], "error": str(ex)})
    if progress is not None:
        progress(total, total)
    return {"output_dir": str(out_dir), "files": files, "failed": failed}


# ---------------------------------------------------------------------------
# 画面用：並び順での採番
#
# 移植元GUI（pdf_evidence_marker.py の generate_evidence_numbers）の規則をそのまま持つ:
#   - 上から順に主番号を振る（開始番号から）。
#   - 「枝番」の印が付いたファイルは、直前のファイルと同じ主番号の枝番になる。
#   - 枝番が続く直前の（印のない）ファイルは「の1」になり、印の付いたファイルが「の2」「の3」…。
#     枝番なしの親番号は作らない（すべて並列の枝番）。
#   - 先頭のファイルは親がいないので、印が付いていても枝番にしない。
# ---------------------------------------------------------------------------

def _natural_key(name: str):
    """「束_2」が「束_10」より前に来る並べ方（数字の部分を数として比べる）。"""
    return [(0, int(t), "") if t.isdigit() else (1, 0, t.casefold())
            for t in re.split(r"(\d+)", normalize_alnum(name)) if t]


def list_pdfs(folder: str) -> List[Path]:
    """フォルダ直下のPDFを自然順で返す（サブフォルダは見ない）。"""
    folder_p = Path(folder)
    if not folder_p.is_dir():
        raise ValueError(f"フォルダが見つかりません: {folder_p}")
    pdfs = [p for p in folder_p.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"]
    return sorted(pdfs, key=lambda p: _natural_key(p.name))


MAX_MAIN_NUMBER = 9999


def number_in_order(branch_flags: List[bool], start: int = 1) -> List[Tuple[int, int]]:
    """各ファイルの (主番号, 枝番) を返す。枝番 0 は枝番なし。"""
    if isinstance(start, bool) or not isinstance(start, int) or not 1 <= start <= MAX_MAIN_NUMBER:
        raise ValueError(f"開始番号は1〜{MAX_MAIN_NUMBER}で指定してください。")
    flags = [bool(f) for f in branch_flags]
    if flags:
        flags[0] = False
    result: List[Tuple[int, int]] = []
    main = start - 1
    branch = 0
    for i, is_branch in enumerate(flags):
        if is_branch:
            branch += 1
        else:
            main += 1
            branch = 1 if i + 1 < len(flags) and flags[i + 1] else 0
        result.append((main, branch))
    if result and result[-1][0] > MAX_MAIN_NUMBER:
        raise ValueError(f"番号が{MAX_MAIN_NUMBER}を超えます。開始番号かファイル数を見直してください。")
    return result


def build_order_plan(entries: List[dict], prefix: str, start: int = 1,
                     style: str = "num3") -> List[dict]:
    """画面の並びから刻印計画を作る（書き込みなし）。

    entries: 上から順に {"path": str, "branch": bool, "rotate": int}。
    戻り値は execute_stamps に渡せる plan（src_name / src_path / evidence_number / out_name / rotate）。
    接頭辞・回転・開始番号が不正なら ValueError。
    """
    pf = validate_prefix(prefix)
    if pf is None:
        raise ValueError(f"証拠の種別「{prefix}」は使えません（10文字以内、記号 \\ / : * ? \" < > | . は不可）。")
    if style not in ("num3", "gou"):
        raise ValueError(f"印字書式が不正です: {style}")
    numbers = number_in_order([e.get("branch", False) for e in entries], start)
    plan: List[dict] = []
    seen: set = set()
    for e, (main, branch) in zip(entries, numbers):
        rotate = _normalize_rotation(e.get("rotate", 0))
        if rotate is None:
            raise ValueError(f"回転は90度単位で指定してください: {e.get('rotate')}")
        src = Path(e["path"])
        out_name = make_filename(pf, main, branch)
        if out_name in seen:   # 規則上起きないが、出力名の重複は必ず止める
            raise ValueError(f"出力名が重複します: {out_name}")
        seen.add(out_name)
        plan.append({
            "src_name": src.name,
            "src_path": str(src),
            "evidence_number": format_stamp_text(pf, main, branch, style),
            "out_name": out_name,
            "rotate": rotate,
        })
    return plan
