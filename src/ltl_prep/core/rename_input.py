"""
ファイル名変換の入力：貼り付けテキストと証拠説明書ファイル（xlsx / csv / docx）から
（号証, 標目）の組を読む。（移植元: LTL-Evidence-Filename-Tool の reader / evidence_source）

【貼り付け】

任意フォーマットのファイルを読み込んで列を推測する方式はやめ、
利用者がスプレッドシート等で「号証」「標目」の2列を選んでコピーし、
そのまま貼り付けたテキストを解釈する。クリップボード経由なら
Excel / スプレッドシート / Word の表 / CSV のいずれを写しても
タブ区切りテキストになるため、形式判定そのものが不要になる。

契約（貼り付けフォーマット）:
  1行 = 1号証。区切りはタブ推奨（2列選択コピーで自動的にタブ区切り）。
  タブが無ければ「2つ以上の連続空白」を列区切りとみなす。
  左が号証セル、右が標目。3列以上貼られても先頭2項目だけ使う。

吸収する揺らぎ:
  - 全角英数字は core 側で半角化（甲００１ → 甲001）。種別漢字は保持。
  - 種別と番号が別セルに割れている形式（"甲" | "1"）→ 連結して "甲1"。
  - 号証セルが空 + 標目だけ埋まる行（結合セルの継承）→ 直上号証を継承。

号証として解釈できない行（見出し・空行・当事者目録など）は自動で無視する。
"""

from __future__ import annotations

import os
import re

from ltl_prep.core.kosho import BRANCH_SEP, RANGE_CHARS, is_kosho_cell, normalize_alnum

Grid = list[list[str]]

# 種別漢字（単独セルで来たら次の番号セルと連結する合図）
_SEIBETSU = ("甲", "乙", "丙", "丁")

# 番号セルの形（種別を除いた部分）。プレフィックス一致ではなく全体一致で、
# "2024年契約書" のような標目を番号と誤認しないようにする。
_BRANCH_SEP = BRANCH_SEP
_NUMCELL_RE = re.compile(
    r"^\s*[A-Za-z]?\s*(?:第)?\s*[0-9]{1,9}\s*(?:号証)?"
    r"(?:\s*[" + _BRANCH_SEP + r"]\s*[0-9]{1,9}(?:\s*[" + re.escape(RANGE_CHARS) + r"]\s*[0-9]{0,9})?)?\s*$"
)


# ---- フィールド分割 ----

def _split_fields(line: str) -> list[str]:
    """1行を列に割る。タブ最優先 → 2連続以上の空白 → 単一空白で2分割。"""
    s = line.rstrip("\r")
    if "\t" in s:
        return s.split("\t")
    multi = re.split(r"[ \u3000]{2,}", s.strip())
    if len(multi) >= 2:
        return multi
    # 単一空白しかない手入力のフォールバック（最初の空白で号証/標目に2分割）
    return re.split(r"[ \u3000]+", s.strip(), maxsplit=1)


def _is_number_cell(s: str) -> bool:
    return bool(_NUMCELL_RE.fullmatch(normalize_alnum(s)))


def _interpret(fields: list[str]) -> tuple[str, str]:
    """フィールド列から (号証セル, 標目) を取り出す。種別/番号分割を吸収。"""
    f = [x.strip() for x in fields]
    while f and not f[-1]:        # 末尾の空セルを落とす
        f.pop()
    if not f:
        return "", ""
    # "甲" | "1" | "標目..." → 号証セルを連結
    if len(f) >= 2 and f[0] in _SEIBETSU and _is_number_cell(f[1]):
        kosho = f[0] + f[1]
        hy = f[2] if len(f) >= 3 else ""
        return kosho, hy
    kosho = f[0]
    hy = f[1] if len(f) >= 2 else ""
    return kosho, hy


# ---- レコード抽出 ----

def records_from(grid: Grid, kosho_col: int, hyoumoku_col: int | None) -> list[tuple[str, str]]:
    """指定列から (番号セル, 標目) を抽出。号証として解釈できる行のみ＝見出し・空行は自動で除外。

    号証列が空でも、直前の号証行があり標目だけ埋まっている場合は
    結合セルの伝播とみなして直上の号証を継承する（甲3 の縦結合 → 甲3, 甲3...）。
    継承時は build_plan 側で重複として検出され、号証重複の警告になる。
    枝番付き（甲3-1, 甲3-2）が別行で正しく入っている通常ケースはそのまま通る。
    """
    recs: list[tuple[str, str]] = []
    last_kosho_cell = ""
    for row in grid:
        cell = row[kosho_col] if kosho_col < len(row) else ""
        hy = ""
        if hyoumoku_col is not None and hyoumoku_col < len(row):
            hy = row[hyoumoku_col]

        if is_kosho_cell(cell):
            last_kosho_cell = cell
            recs.append((cell, hy))
        elif not cell.strip() and last_kosho_cell and hy.strip():
            # 号証列が空 + 標目が埋まっている → 結合セルの継承
            recs.append((last_kosho_cell, hy))
    return recs


def _pair_alternating(lines: list[str]) -> list[tuple[str, str]] | None:
    """改行区切りに化けた [号証, 標目, 号証, 標目, ...] を号証/標目ペアへ復元する。

    小型LLM（例: gemma）が pasted_text を組み立てる際、号証と標目の間のタブを
    改行に化けさせ、各値が1行ずつ交互に並ぶことがある。この一次元の並びを救済する。

    発火条件（いずれか欠けたら None を返し通常経路へフォールバック）:
      - どの行も内部区切り（タブ／連続空白／単一空白）を持たない＝単一トークン
        （＝正規のタブ貼り付け・スペース区切り手入力はここで弾かれ影響を受けない）
      - 行数が偶数、かつ「号証／非号証」が先頭号証から厳密に交互
    """
    for ln in lines:
        if len(_split_fields(ln)) >= 2:
            return None                      # 内部区切りあり＝化けていない → 通常経路へ
    if len(lines) < 2 or len(lines) % 2 != 0:
        return None
    recs: list[tuple[str, str]] = []
    for i in range(0, len(lines), 2):
        kosho, hy = lines[i], lines[i + 1]
        if not is_kosho_cell(kosho) or is_kosho_cell(hy):
            return None                      # 交互（号証→非号証）になっていない
        recs.append((kosho, hy))
    return recs


def parse_pasted(text: str) -> list[tuple[str, str]]:
    """貼り付けテキストを (号証セル, 標目) のリストに解釈する。

    各行を (号証セル, 標目) の2列グリッドへ正規化し、records_from に通す。
    これにより結合セル継承・見出し除外を既存ロジックと共有する。

    号証は取れたが標目が全て空になった場合、タブが改行に化けた（LLM経由の）
    可能性があるため、交互ペア復元（_pair_alternating）を試みる。
    """
    grid: Grid = []
    for line in text.splitlines():
        if not line.strip():
            continue
        kosho, hy = _interpret(_split_fields(line))
        grid.append([kosho, hy])
    recs = records_from(grid, 0, 1)

    # 号証は読めたのに標目が全滅 → タブ→改行化けを疑い、交互ペア復元を試す
    if recs and all(not hy for _, hy in recs):
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        recovered = _pair_alternating(lines)
        if recovered:
            return recovered
    return recs


# ===== 証拠説明書ファイルの読み取り =====

# docx（WordprocessingML）名前空間
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
# document.xml の展開後サイズ上限
_MAX_XML_BYTES = 50 * 1024 * 1024


def _cell(v) -> str:
    """セル値を文字列へ。None は空文字。前後空白と改行由来の空白は保持せず整える。"""
    if v is None:
        return ""
    return str(v).strip()


def _norm_header(s: str) -> str:
    """ヘッダ判定用の正規化：全角英数半角化＋全ての空白（半角/全角/改行）除去。"""
    t = normalize_alnum(str(s or ""))
    for ch in (" ", "　", "\n", "\r", "\t"):
        t = t.replace(ch, "")
    return t


def _detect_columns(grid: Grid) -> tuple[int, int, int]:
    """グリッドからヘッダ行を探し (号証列, 標目列, ヘッダ行index) を返す。
    見つからなければ (0, 1, -1)＝先頭2列を号証/標目とみなす。"""
    for i, row in enumerate(grid):
        norm = [_norm_header(c) for c in row]
        kcol = next((j for j, v in enumerate(norm) if v == "号証"), None)
        hcol = next((j for j, v in enumerate(norm) if v == "標目"), None)
        if kcol is not None and hcol is not None:
            return kcol, hcol, i
    return 0, 1, -1


def _grid_to_records(grid: Grid) -> list[tuple[str, str]]:
    """列検出→ヘッダ以降（無ければ全体）を records_from に通す。"""
    kcol, hcol, header_i = _detect_columns(grid)
    body = grid[header_i + 1:] if header_i >= 0 else grid
    return records_from(body, kcol, hcol)


# ---- 各形式 → グリッド ----

# 読む範囲の上限。証拠説明書は数百行・数列なので十分。シートが宣言する範囲（XFD1048576 など）
# まで空のセルを作ってメモリを使い切るのを防ぐ（レビュー H5）
MAX_GRID_ROWS = 2000
MAX_GRID_COLS = 50
_MAX_ZIP_TOTAL = 200 * 1024 * 1024   # xlsx の展開後の大きさの合計の上限


def _xlsx_grid(path: str) -> Grid:
    import zipfile

    import openpyxl  # 遅延import（GUI/paste経路には不要）
    with zipfile.ZipFile(path) as z:
        if sum(i.file_size for i in z.infolist()) > _MAX_ZIP_TOTAL:
            raise ValueError("ファイルが大きすぎるため読み込めません。")
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        ws = wb.active
        rows = ws.iter_rows(min_row=1, max_row=MAX_GRID_ROWS, min_col=1, max_col=MAX_GRID_COLS,
                            values_only=True)
        grid = [[_cell(v) for v in row] for row in rows]
        while grid and not any(grid[-1]):   # 宣言だけの空の行を落とす
            grid.pop()
        return grid
    finally:
        wb.close()


def _csv_grid(path: str) -> Grid:
    import csv
    # 日本語CSVは utf-8(BOM) か cp932 が大半。順に試す。
    for enc in ("utf-8-sig", "cp932"):
        try:
            with open(path, newline="", encoding=enc) as f:
                return _csv_rows(csv.reader(f))
        except UnicodeDecodeError:
            continue
    # 最後の砦：置換読みで壊さず通す
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        return _csv_rows(csv.reader(f))


def _csv_rows(reader) -> Grid:
    import itertools
    return [[_cell(c) for c in row[:MAX_GRID_COLS]] for row in itertools.islice(reader, MAX_GRID_ROWS)]


def _docx_grid(path: str) -> Grid:
    """word/document.xml のテーブルを標準ライブラリだけで読む（python-docx不要）。
    複数テーブルは行を連結。列検出でヘッダを拾うので混在しても号証表を選べる。"""
    import zipfile
    import xml.etree.ElementTree as ET

    with zipfile.ZipFile(path) as z:
        info = z.getinfo("word/document.xml")
        if info.file_size > _MAX_XML_BYTES:   # 展開後が極端に大きいもの（zip爆弾）を読まない
            raise ValueError("文書が大きすぎるため読み込めません。")
        xml = z.read(info)
    root = ET.fromstring(xml)
    grid: Grid = []
    for tbl in root.iter(f"{_W}tbl"):
        for tr in tbl.iter(f"{_W}tr"):
            row: list[str] = []
            for tc in tr.iter(f"{_W}tc"):
                # セル内の全 w:t を連結（段落跨ぎも1セルとして）
                texts = [t.text or "" for t in tc.iter(f"{_W}t")]
                row.append(_cell("".join(texts)))
            if row:
                grid.append(row)
    return grid


_READERS = {".xlsx": _xlsx_grid, ".csv": _csv_grid, ".docx": _docx_grid}
SUPPORTED_EXTS = tuple(_READERS)


def read_records(path: str) -> list[tuple[str, str]]:
    """証拠説明書ファイル（xlsx/csv/docx）から (号証, 標目) のリストを読む。
    未対応拡張子・ファイル不在は ValueError。中身は一切書き換えない。"""
    p = os.path.abspath(os.path.expanduser(str(path).strip()))
    if not os.path.isfile(p):
        raise ValueError(f"ファイルが見つかりません: {p}")
    ext = os.path.splitext(p)[1].lower()
    fn = _READERS.get(ext)
    if fn is None:
        raise ValueError(f"未対応の形式です（{ext or '拡張子なし'}）。対応: {', '.join(SUPPORTED_EXTS)}")
    return _grid_to_records(fn(p))
