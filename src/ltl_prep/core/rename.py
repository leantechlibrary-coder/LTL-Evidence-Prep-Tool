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
from ltl_prep.core.pdf_active import active_content, remove_active_content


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


def folder_pdf_stats(folder: str) -> tuple[int, int]:
    """フォルダ直下の (PDF総数, 号証として読めるPDF数) を返す。
    フォルダ選択直後の事前チェック用。サブフォルダは見ない（scan_pdfs_all と同じ範囲）。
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


def _names(paths) -> str:
    return "、".join(os.path.basename(p) for p in paths)


def _first_time(seen: set, value) -> bool:
    """初めて出てきたものなら覚えて True。"""
    if value in seen:
        return False
    seen.add(value)
    return True


class _Planner:
    """号証の行を1つずつ、フォルダのPDFと突き合わせる。"""

    def __init__(self, folder: str):
        self.pdfs = scan_pdfs_all(folder)
        self.used: set[tuple] = set()            # 行と結び付いた号証
        self._rows: set = set()                  # もう出てきた行の号証
        self._new_names: dict[str, str] = {}     # もう使う出力名（大文字・小文字は区別しない）→ 元のPDF

    def plan(self, num_cell: str, hyoumoku: str) -> Plan | None:
        """1行の計画。号証として読めない行は None。"""
        parsed = parse_cell(num_cell)
        if parsed is None:
            return None
        if isinstance(parsed, KoshoRange):
            return self._merge(parsed, hyoumoku)
        return self._rename(parsed, hyoumoku)

    def _rename(self, kosho: Kosho, hyoumoku: str) -> Plan:
        """単独号証（リネーム）。"""
        key = kosho.key()
        if not _first_time(self._rows, key):
            return Plan(STATUS_COLLISION, kosho, hyoumoku, None, None, None)
        entries = self.pdfs.get(key)
        if not entries:
            return Plan(STATUS_NO_PDF, kosho, hyoumoku, None, None, None)
        self.used.add(key)
        if len(entries) > 1:   # どれを使うか黙って決めない（要確認）
            names = _names(p for _, p in entries)
            return Plan(STATUS_COLLISION, kosho, hyoumoku, None, f"同じ号証のPDFが複数: {names}", None)
        path = entries[0][1]
        new_name = build_filename(kosho, hyoumoku)
        owner = self._new_names.setdefault(new_name.lower(), path)   # この名前を先に取ったPDF
        status = STATUS_RENAME if owner == path else STATUS_COLLISION
        return Plan(status, kosho, hyoumoku, path, os.path.basename(path), new_name)

    def _branches(self, kr: KoshoRange) -> tuple[list[tuple], list[int]]:
        """束ねる号証（枝番順）と、足りない枝番。

        開いた表記（甲001-1~）は lo 以降にあるもの全部、閉じた範囲は lo〜hi。
        """
        if kr.open_ended:
            head = (kr.seibetsu, kr.kigou, kr.number)
            found = [k for k in self.pdfs if k[:3] == head and k[3] is not None and k[3] >= kr.lo]
            return sorted(found, key=lambda k: k[3]), []
        keys = kr.branch_keys()
        return [k for k in keys if k in self.pdfs], [k[3] for k in keys if k not in self.pdfs]

    def _merge(self, kr: KoshoRange, hyoumoku: str) -> Plan:
        """範囲表記（結合）。"""
        def warn(status: str, note: str) -> Plan:
            return Plan(status, None, hyoumoku, None, note, None)

        label = kr.code()
        if not _first_time(self._rows, kr):
            return warn(STATUS_COLLISION, label[:label.index("~") + 1])
        if kr.too_wide:
            return warn(STATUS_NO_PDF, f"{label}（枝番の範囲が広すぎるか逆順です。確かめてください）")
        keys, missing = self._branches(kr)
        if missing:   # 一部でも欠けていたら結合しない（証拠の取りこぼし防止）
            shown = ",".join(map(str, missing[:10])) + (f" ほか{len(missing) - 10}件" if len(missing) > 10 else "")
            return warn(STATUS_NO_PDF, f"{label}（欠番: {shown}）")
        if not keys:
            return warn(STATUS_NO_PDF, label)
        dups = [k for k in keys if len(self.pdfs[k]) > 1]
        if dups:   # 同じ号証のPDFが2つ以上ある枝番がある → どれを束ねるか決めない
            self.used.update(dups)
            names = _names(p for k in dups for _, p in self.pdfs[k])
            return warn(STATUS_COLLISION, f"{label}（同じ号証のPDFが複数: {names}）")
        self.used.update(keys)
        paths = [self.pdfs[k][0][1] for k in keys]
        new_name = build_range_filename(kr, hyoumoku)
        if new_name.lower() in self._new_names:
            return Plan(STATUS_COLLISION, None, hyoumoku, None, _names(paths), new_name)
        self._new_names[new_name.lower()] = paths[0]
        return Plan(STATUS_MERGE, None, hyoumoku, None, _names(paths), new_name, source_paths=paths)

    def leftovers(self) -> list[Plan]:
        """行がないPDF＝対象外。号証の順（甲乙丙丁の順）に並べる。"""
        rest = [k for k in self.pdfs if k not in self.used]
        rest.sort(key=lambda k: ("甲乙丙丁".index(k[0]), k[1], k[2], k[3] or 0))
        return [Plan(STATUS_NOT_IN_TEMPLATE, kosho, "", path, os.path.basename(path), None)
                for k in rest for kosho, path in self.pdfs[k]]


def build_plan(folder: str, records: list[tuple[str, str]]) -> list[Plan]:
    """計画を作る（実行しない）。records: [(番号セル, 標目), ...]
    単独号証はリネーム、範囲表記（甲001-1~2）は結合プランにする。"""
    planner = _Planner(folder)
    plans: list[Plan] = []
    for i, (num_cell, hyoumoku) in enumerate(records):
        plan = planner.plan(num_cell, hyoumoku)
        if plan is not None:
            plan.record = i   # 画面で標目を直したとき、どの行の標目かを知るため
            plans.append(plan)
    return plans + planner.leftovers()


OUTPUT_SUFFIX = "_提出用"

# 提出前に知らせる、PDFの見えにくい中身（レビュー M8）。証拠の改変にならないよう勝手には消さず、
# 利用者が「作成者などの情報を消す」を選んだときだけ、作成者などの情報と JavaScript・自動の動作を消す。
# 注釈・添付ファイルは証拠の一部なので消さない。
_PLAIN_INFO = {"Producer", "CreationDate", "ModDate", "Trapped"}   # 作った人が分からないもの（知らせない）
_OBJECT_INFO = ("Metadata", "PieceInfo")   # ページや画像ごとに付く、作成者などの情報
_NESTED_INFO = re.compile(r"/Metadata\s+\d+\s+\d+\s+R\b")   # 中の辞書に書かれたもの（貼り付けた図などにある）


def _info_keys(doc) -> list[tuple[int, str]]:
    """作成者などの情報が書かれた所（オブジェクトの番号, キー）。会社名などの独自の欄も含む。"""
    typ, value = doc.xref_get_key(-1, "Info")
    info = int(value.split()[0]) if typ == "xref" else 0
    found = []
    for xref in range(1, doc.xref_length()):
        try:
            keys = doc.xref_get_keys(xref)
        except Exception:  # noqa: BLE001 — 辞書でないもの・壊れたものは飛ばす
            continue
        for key in keys:
            typ, value = doc.xref_get_key(xref, key)
            if (key in _OBJECT_INFO or (xref == info and key not in _PLAIN_INFO)
                    or (typ in ("dict", "array") and _NESTED_INFO.search(value))):
                if typ != "null" and value.strip():
                    found.append((xref, key))
    return found


def _has_info(doc) -> bool:
    if _info_keys(doc):
        return True
    meta = doc.metadata or {}   # 情報がファイルの末尾に直接書かれているもの
    return any((meta.get(k) or "").strip() for k in ("author", "title", "subject", "keywords", "creator"))


def _remove_info(doc) -> None:
    for xref, key in _info_keys(doc):
        value = doc.xref_get_key(xref, key)[1]
        nested = key not in _OBJECT_INFO and _NESTED_INFO.search(value)
        doc.xref_set_key(xref, key, _NESTED_INFO.sub("", value) if nested else "null")
    doc.xref_set_key(-1, "Info", "null")
    doc.set_metadata({})
    doc.del_xml_metadata()


def pdf_extras(path: str) -> list[str]:
    """PDFが持つ、画面では見えにくい中身の種類（作成者などの情報・添付ファイル・注釈・JavaScript）。"""
    found: list[str] = []
    try:
        with pymupdf.open(path) as doc:
            if doc.needs_pass or doc.is_encrypted:
                return []
            if _has_info(doc):
                found.append("作成者などの情報")
            if doc.embfile_count():
                found.append("添付ファイル")
            if any(page.first_annot is not None for page in doc):
                found.append("注釈")
            if active_content(doc):
                found.append("JavaScript・自動の動作")
    except Exception:  # noqa: BLE001 — 読めないものは書き出しの段で失敗として出る
        return []
    return found


def _copy_stripped(src: str, dest) -> None:
    """作成者などの情報と JavaScript・自動の動作を消して新規保存する（ページ・注釈・添付はそのまま）。"""
    with pymupdf.open(src) as doc:
        _remove_info(doc)
        remove_active_content(doc)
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
            _remove_info(out)
            remove_active_content(out)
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
