"""
ファイル名変換：証拠説明書の（号証, 標目）とフォルダ内のPDFを突き合わせ、提出用の一式を作る。
（移植元: LTL-Evidence-Filename-Tool core.py。pypdf を PyMuPDF に置き換え、出力は safepath 経由）

元フォルダは一切変更しない。出力は「元フォルダ名_提出用」という新しいフォルダへ書く
（作業フォルダの段階フォルダから来たときは、同じ作業フォルダの「4_提出用」）。
提出用フォルダにはPDFだけを置く（mints への誤アップロード防止のため、記録ファイルは置かない）。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

import pymupdf

from ltl_prep.core import safepath
from ltl_prep.core.kosho import (
    Kosho,
    KoshoRange,
    build_filename,
    build_range_filename,
    parse_cell,
    parse_kosho,
)


STATUS_RENAME = "rename"          # テンプレに行があり、PDFもある（通常）
STATUS_MERGE = "merge"            # 範囲表記の束を結合する（複数ソース→1出力）
STATUS_NO_PDF = "no_pdf"          # テンプレに行があるのにPDFが無い／束が欠けている（警告）
STATUS_NOT_IN_TEMPLATE = "skip"   # PDFはあるがテンプレに行が無い（対象外）
STATUS_COLLISION = "collision"    # 号証重複・生成名衝突（要確認）

WARN_STATUSES = (STATUS_NO_PDF, STATUS_COLLISION)


@dataclass
class Plan:
    status: str
    kosho: Kosho | None
    hyoumoku: str
    current_path: str | None
    current_name: str | None
    new_name: str | None
    source_paths: list[str] | None = None  # 結合時の元ファイル群（枝番順）
    record: int | None = None              # もとになった records の位置（対象外の行は None）

    @property
    def will_rename(self) -> bool:
        return self.status == STATUS_RENAME

    @property
    def will_merge(self) -> bool:
        return self.status == STATUS_MERGE

    @property
    def will_output(self) -> bool:
        return self.status in (STATUS_RENAME, STATUS_MERGE)


def scan_pdfs_all(folder: str) -> dict[tuple, list[tuple[Kosho, str]]]:
    """フォルダ内のPDFを号証キー→[(Kosho, 絶対パス), ...]（名前順）で返す。号証が取れないものは無視。

    同じ号証と読めるPDF（「甲001.pdf」と「甲第1号証.pdf」など）は、全部をリストに入れる。
    """
    result: dict[tuple, list[tuple[Kosho, str]]] = {}
    for name in sorted(os.listdir(folder)):
        if not name.lower().endswith(".pdf"):
            continue
        k = parse_kosho(name)
        if k is None:
            continue
        result.setdefault(k.key(), []).append((k, os.path.join(folder, name)))
    return result


def scan_pdfs(folder: str) -> dict[tuple, tuple[Kosho, str]]:
    """フォルダ内のPDFを号証キー→(Kosho, 絶対パス)で返す。同じ号証が2つ以上あるキーは入れない
    （どれを使うかを黙って決めないため。重複は scan_pdfs_all で調べる）。"""
    return {key: entries[0] for key, entries in scan_pdfs_all(folder).items() if len(entries) == 1}


def folder_pdf_stats(folder: str) -> tuple[int, int]:
    """フォルダ直下の (PDF総数, 号証として読めるPDF数) を返す。
    フォルダ選択直後の事前チェック用。サブフォルダは見ない（scan_pdfs と同じ範囲）。
    """
    total = 0
    recognizable = 0
    try:
        names = os.listdir(folder)
    except OSError:
        return (0, 0)
    for name in names:
        if not name.lower().endswith(".pdf"):
            continue
        total += 1
        if parse_kosho(name) is not None:
            recognizable += 1
    return (total, recognizable)


def _collect_open_branches(pdf_map: dict, kr: KoshoRange) -> list[tuple]:
    """開いた表記（甲001-1~）: 同一号証で枝番 >= lo のキーを枝番順に集める。"""
    found = [
        key for key in pdf_map
        if key[0] == kr.seibetsu and key[1] == kr.kigou
        and key[2] == kr.number and key[3] is not None and key[3] >= kr.lo
    ]
    return sorted(found, key=lambda k: k[3])


def build_plan(folder: str, records: list[tuple[str, str]]) -> list[Plan]:
    """計画を作る（実行しない）。records: [(番号セル, 標目), ...]
    単独号証はリネーム、範囲表記（甲001-1~2）は結合プランにする。"""
    all_map = scan_pdfs_all(folder)
    dup_map = {k: v for k, v in all_map.items() if len(v) > 1}
    pdf_map = {k: v[0] for k, v in all_map.items()}
    matched_keys: set[tuple] = set()
    seen_record_keys: set[tuple] = set()
    new_name_owner: dict[str, str] = {}
    plans: list[Plan] = []

    for rec_i, (num_cell, hyoumoku) in enumerate(records):
        first = len(plans)
        try:
            parsed = parse_cell(num_cell)
            if parsed is None:
                continue

            # ---- 範囲表記（結合） ----
            if isinstance(parsed, KoshoRange):
                kr = parsed
                rkey = (kr.seibetsu, kr.kigou, kr.number, kr.lo, kr.hi)
                if rkey in seen_record_keys:
                    plans.append(Plan(STATUS_COLLISION, None, hyoumoku, None,
                                      f"{kr.seibetsu}{kr.kigou}{kr.number:03d}-{kr.lo}~", None))
                    continue
                seen_record_keys.add(rkey)

                if kr.too_wide:
                    plans.append(Plan(STATUS_NO_PDF, None, hyoumoku, None,
                                      f"{kr.seibetsu}{kr.kigou}{kr.number:03d}-{kr.lo}~{kr.hi or ''}"
                                      "（枝番の範囲が広すぎるか逆順です。確かめてください）", None))
                    continue

                if kr.open_ended:
                    # 開いた表記＝lo以降の存在分をすべて束ねる（飛び番フォールバックの出口）
                    ordered = _collect_open_branches(pdf_map, kr)
                    missing: list[int] = []
                    open_out = True
                else:
                    # 閉じた範囲＝lo..hi が全部そろって初めて結合（欠けは結合しない）
                    ordered, missing = [], []
                    for key in kr.branch_keys():
                        if key in pdf_map:
                            ordered.append(key)
                        else:
                            missing.append(key[3])
                    open_out = False

                label = (f"{kr.seibetsu}{kr.kigou}{kr.number:03d}-{kr.lo}~"
                         + ("" if kr.hi is None else str(kr.hi)))

                if not ordered or missing:
                    # 束が空 or 一部欠落 → 警告。結合しない（証拠の取りこぼし防止）。
                    shown = ",".join(map(str, missing[:10])) + (f" ほか{len(missing) - 10}件" if len(missing) > 10 else "")
                    note = label if not missing else f"{label}（欠番: {shown}）"
                    plans.append(Plan(STATUS_NO_PDF, None, hyoumoku, None, note, None))
                    continue

                dups = [k for k in ordered if k in dup_map]
                if dups:
                    # 同じ号証のPDFが2つ以上ある枝番がある → どれを束ねるか決めない
                    for k in dups:
                        matched_keys.add(k)
                    names = "、".join(os.path.basename(p) for k in dups for _, p in dup_map[k])
                    plans.append(Plan(STATUS_COLLISION, None, hyoumoku, None,
                                      f"{label}（同じ号証のPDFが複数: {names}）", None))
                    continue

                source_paths = [pdf_map[k][1] for k in ordered]
                for k in ordered:
                    matched_keys.add(k)
                hi_out = ordered[-1][3] if open_out else kr.hi
                new_name = build_range_filename(
                    kr.seibetsu, kr.kigou, kr.number, kr.lo, hi_out, hyoumoku,
                    open_ended=open_out,
                )
                current_name = "、".join(os.path.basename(p) for p in source_paths)

                lower = new_name.lower()
                if lower in new_name_owner:
                    plans.append(Plan(STATUS_COLLISION, None, hyoumoku, None, current_name, new_name))
                    continue
                new_name_owner[lower] = source_paths[0]

                plans.append(Plan(STATUS_MERGE, None, hyoumoku, None, current_name,
                                  new_name, source_paths=source_paths))
                continue

            # ---- 単独号証（リネーム） ----
            kosho = parsed
            key = kosho.key()
            if key in seen_record_keys:
                plans.append(Plan(STATUS_COLLISION, kosho, hyoumoku, None, None, None))
                continue
            seen_record_keys.add(key)

            if key in dup_map:
                # 同じ号証と読めるPDFが2つ以上 → どれを使うか黙って決めない（要確認）
                matched_keys.add(key)
                names = "、".join(os.path.basename(p) for _, p in dup_map[key])
                plans.append(Plan(STATUS_COLLISION, kosho, hyoumoku, None,
                                  f"同じ号証のPDFが複数: {names}", None))
                continue

            entry = pdf_map.get(key)
            if entry is None:
                plans.append(Plan(STATUS_NO_PDF, kosho, hyoumoku, None, None, None))
                continue

            _, path = entry
            matched_keys.add(key)
            current_name = os.path.basename(path)
            new_name = build_filename(kosho, hyoumoku)

            lower = new_name.lower()
            if lower in new_name_owner and new_name_owner[lower] != path:
                plans.append(Plan(STATUS_COLLISION, kosho, hyoumoku, path, current_name, new_name))
                continue
            new_name_owner[lower] = path

            plans.append(Plan(STATUS_RENAME, kosho, hyoumoku, path, current_name, new_name))
        finally:
            for p in plans[first:]:
                p.record = rec_i   # 画面で標目を直したとき、どの行の標目かを知るため

    # テンプレに無いPDF = 対象外（結合に消費された枝番は matched 済みなので出ない）
    # 号証の順に並べる（フォルダの読み取り順に左右されないように）
    # 種別は甲乙丙丁の順（文字コード順だと乙が甲より前になる）
    order = {s: i for i, s in enumerate("甲乙丙丁")}
    for key, entries in sorted(all_map.items(),
                               key=lambda kv: (order.get(kv[0][0], 9), kv[0][1], kv[0][2], kv[0][3] or 0)):
        if key not in matched_keys:
            for kosho, path in entries:
                plans.append(Plan(STATUS_NOT_IN_TEMPLATE, kosho, "", path, os.path.basename(path), None))

    return plans


OUTPUT_SUFFIX = "_提出用"

# 提出前に知らせる、PDFの見えにくい中身（レビュー M8）。証拠の改変にならないよう勝手には消さず、
# 利用者が「作成者などの情報を消す」を選んだときだけ、作成者などの情報と JavaScript・自動の動作を消す。
# 注釈・添付ファイルは証拠の一部なので消さない。
_META_KEYS = ("author", "title", "subject", "keywords", "creator")

# 押したときに動く /A・/Next のうち、消すもの（スクリプトの実行と、外部プログラムの起動）。
_RISKY_ACTION = re.compile(r"/S\s*/(?:JavaScript|Launch)\b")
_GOTO_ACTION = re.compile(r"/S\s*/GoTo\b")
_REF = re.compile(r"(\d+)\s+\d+\s+R\b")
_NAMES_JS = re.compile(r"/JavaScript(?!\s*null\b)")


def _resolved(doc, typ: str, val: str) -> str:
    """キーの値の文字列。参照（12 0 R）なら、参照先のオブジェクトの中身も足す。"""
    if typ not in ("xref", "array", "dict"):
        return val
    parts = [val]
    if typ in ("xref", "array"):
        for m in _REF.finditer(val):
            try:
                parts.append(doc.xref_object(int(m.group(1)), compressed=True))
            except Exception:  # noqa: BLE001 — 壊れた参照は無視する
                pass
    return " ".join(parts)


def _active_content(doc) -> list[tuple[int, str]]:
    """JavaScript・自動の動作として消す (xref, キー) の一覧。
    - /AA（ページ・注釈・入力欄などを開いた・閉じた・触ったときに自動で動くもの）はすべて
    - 文書の /Names の /JavaScript（開いたときに読み込まれるスクリプト）
    - 文書を開いたときの /OpenAction（ページへ移動するだけのものは残す）
    - リンクなどを押したときの /A・続きの /Next のうち、JavaScript と外部プログラムの起動
    ページ・注釈・添付ファイルそのものには触らない。
    """
    found: list[tuple[int, str]] = []
    cat = doc.pdf_catalog()
    for xref in range(1, doc.xref_length()):
        try:
            keys = doc.xref_get_keys(xref)
        except Exception:  # noqa: BLE001 — 辞書でないもの・壊れたものは飛ばす
            continue
        for key in keys:
            if key not in ("AA", "JavaScript", "A", "Next") and not (key == "OpenAction" and xref == cat):
                continue
            typ, val = doc.xref_get_key(xref, key)
            if typ == "null":   # 消したあと（null は書いていないのと同じ）
                continue
            if key in ("AA", "JavaScript"):
                found.append((xref, key))
            else:
                text = _resolved(doc, typ, val)
                if key == "OpenAction":
                    if typ == "array" or (_GOTO_ACTION.search(text) and "/Next" not in text):
                        continue
                    found.append((xref, key))
                elif _RISKY_ACTION.search(text):
                    found.append((xref, key))
    typ, val = doc.xref_get_key(cat, "Names")
    if typ == "dict" and _NAMES_JS.search(val):
        found.append((cat, "Names/JavaScript"))
    return found


def _remove_active_content(doc) -> None:
    """JavaScript・自動の動作を消す（キーの値を null にする。PDFでは書いていないのと同じ扱い。
    使われなくなった中身は保存時に捨てる）。"""
    for xref, key in _active_content(doc):
        doc.xref_set_key(xref, key, "null")


def pdf_extras(path: str) -> list[str]:
    """PDFが持つ、画面では見えにくい中身の種類（作成者などの情報・添付ファイル・注釈・JavaScript）。"""
    found: list[str] = []
    try:
        with pymupdf.open(path) as doc:
            if doc.needs_pass or doc.is_encrypted:
                return []
            meta = doc.metadata or {}
            if any((meta.get(k) or "").strip() for k in _META_KEYS) or doc.get_xml_metadata().strip():
                found.append("作成者などの情報")
            if doc.embfile_count():
                found.append("添付ファイル")
            if any(page.first_annot is not None for page in doc):
                found.append("注釈")
            if _active_content(doc):
                found.append("JavaScript・自動の動作")
    except Exception:  # noqa: BLE001 — 読めないものは書き出しの段で失敗として出る
        return []
    return found


def _copy_stripped(src: str, dest) -> None:
    """作成者などの情報と JavaScript・自動の動作を消して新規保存する（ページ・注釈・添付はそのまま）。"""
    with pymupdf.open(src) as doc:
        doc.set_metadata({})
        doc.del_xml_metadata()
        _remove_active_content(doc)
        safepath.save_pdf_new(doc, dest, garbage=1)


def _merge_pdfs(source_paths: list[str], dest, strip: bool = False) -> None:
    """枝番束を1ファイルに結合（ページ連結）して新規保存する。
    結合した新しいPDFは元の作成者などの情報を持たない。strip なら JavaScript・自動の動作も消す。"""
    out = pymupdf.open()
    try:
        for p in source_paths:
            with pymupdf.open(p) as src:
                out.insert_pdf(src)
        if strip:
            _remove_active_content(out)
        safepath.save_pdf_new(out, dest, garbage=3, deflate=True)
    finally:
        out.close()


def execute(plans: list[Plan], src_folder: str,
            strip_metadata: bool = False) -> tuple[list[tuple[Plan, bool, str]], str]:
    """提出物一式を（元フォルダ名）_提出用 に生成する。元フォルダは一切変更しない。
    - 単独号証: 原本を正規名でコピー
    - 範囲表記: 枝番束を結合して範囲名で出力
    strip_metadata なら、作成者などの情報と JavaScript・自動の動作を消して書き出す（注釈・添付は残す）。
    1件の失敗では止めず、各プランの結果を返す。
    戻り値: (各プランの結果, 出力フォルダの絶対パス)
    """
    out_dir = safepath.make_output_dir(src_folder, OUTPUT_SUFFIX, safepath.STEP_RENAME)
    results: list[tuple[Plan, bool, str]] = []

    for p in plans:
        if not p.will_output:
            continue
        assert p.new_name
        try:
            dest = safepath.safe_output_path(out_dir, p.new_name)
        except safepath.UnsafePathError as e:
            results.append((p, False, f"失敗: {e}"))
            continue
        try:
            if p.will_merge:
                assert p.source_paths
                _merge_pdfs(p.source_paths, dest, strip=strip_metadata)
                results.append((p, True, "結合完了"))
            else:
                assert p.current_path
                if strip_metadata:
                    _copy_stripped(p.current_path, dest)
                else:
                    safepath.copy_new(p.current_path, dest)
                results.append((p, True, "リネーム完了"))
        except Exception as e:  # noqa: BLE001 - PDF破損等も含めて1件失敗で止めない
            results.append((p, False, f"失敗: {e}"))

    return results, str(out_dir)
