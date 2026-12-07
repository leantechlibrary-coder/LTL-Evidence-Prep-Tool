"""番号付与の候補：既存の証拠説明書の表と、番号を付けるPDFを突き合わせて、並び順と番号の候補を出す。

AIは使わず、PCの中だけで調べる（ローカル推定）。候補は提案で、確定は人がする
（画面に並べ替えて見せ、人が確かめてから「番号を付ける」を押す）。

突き合わせの手がかり（PDFごと・説明書の行ごとに点をつける）:
  - PDFの1ページ目に号証の印（「甲第3号証」等）があり、行の号証と一致する → 決め手
  - ファイル名に号証（「甲003」等）があり、行の号証と一致する → 決め手
  - 標目の文字が、1ページ目の文字（テキスト層）やファイル名に含まれる度合い
  - 作成年月日が1ページ目の日付と一致する（和暦・西暦を同じ日付として比べる）
  - 作成者の文字が1ページ目に含まれる度合い
テキスト層のないPDF（画像だけ）は、1ページ目の上半分をローカルOCRで読む（モデルがあるとき）。
「含まれる度合い」は2文字ずつの組（バイグラム）がどれだけ見つかるかで測る。

1つの行には1つのPDFだけを当てる（点の高い組から順に決める）。
確信度は、点の高さと、2番目に良い行との差で「高・中・低」に分ける。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from ltl_prep.core import kosho as kosho_mod
from ltl_prep.core.rename_input import read_grid

HIGH, MID, LOW, NONE = "高", "中", "低", "なし"

MIN_SCORE = 0.25          # これ未満の組は当てない
TEXT_PAGES = 2            # 読むページ数（先頭から）
MAX_TEXT_CHARS = 4000     # 1ファイルから読む文字数の上限
MAX_ROWS = 2000
MAX_FILES = 2000

W_TITLE = 0.55
W_DATE = 0.25
W_AUTHOR = 0.20

_ERA_BASE = {"令和": 2018, "R": 2018, "平成": 1988, "H": 1988, "昭和": 1925, "S": 1925}
_WAREKI_RE = re.compile(r"(令和|平成|昭和|R|H|S)\s*([0-9]{1,2}|元)\s*[年.\-/]\s*([0-9]{1,2})\s*[月.\-/]\s*([0-9]{1,2})")
_SEIREKI_RE = re.compile(r"((?:19|20)[0-9]{2})\s*[年.\-/]\s*([0-9]{1,2})\s*[月.\-/]\s*([0-9]{1,2})")
_COPY_WORDS = re.compile(r"[(（]?\s*(?:の)?(?:写し|写|原本|謄本|抄本|コピー)\s*[)）]?")


@dataclass(frozen=True)
class ScheduleRow:
    index: int                    # 説明書の中での順番（0始まり）
    kosho: kosho_mod.Kosho
    title: str = ""
    date: tuple[int, int, int] | None = None
    author: str = ""

    @property
    def label(self) -> str:
        return self.kosho.label()


@dataclass(frozen=True)
class OrderHint:
    path: str
    row: ScheduleRow | None       # 当てた行（見つからなければ None）
    score: float
    level: str                    # 高・中・低・なし
    reasons: tuple[str, ...] = ()


@dataclass
class OrderEstimate:
    hints: list[OrderHint]        # 説明書の順。見つからないPDFは最後
    missing_rows: list[ScheduleRow] = field(default_factory=list)   # PDFが見つからない行
    skipped_cells: int = 0        # 号証として読めなかった行（範囲表記など）
    ocr_files: int = 0            # テキスト層がなく OCR で読んだPDFの数


# --- 文字の扱い --------------------------------------------------------------

def _norm(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(s or "")))


def clean_title(title: str) -> str:
    """標目から「写し」「原本」などを除く（突き合わせには使わないため）。"""
    return _norm(_COPY_WORDS.sub("", unicodedata.normalize("NFKC", str(title or ""))))


def _grams(s: str) -> set[str]:
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def containment(needle: str, haystack_grams: set[str]) -> float:
    """needle の2文字組のうち、haystack に見つかる割合（0〜1）。"""
    g = _grams(needle)
    if not g:
        return 0.0
    return len(g & haystack_grams) / len(g)


def parse_date(text: str) -> tuple[int, int, int] | None:
    """「令和6年4月1日」「R6.4.1」「2024/4/1」「2024-04-01 00:00:00」を (年, 月, 日) にする。"""
    s = unicodedata.normalize("NFKC", str(text or ""))
    m = _WAREKI_RE.search(s)
    if m:
        y = 1 if m.group(2) == "元" else int(m.group(2))
        ymd = (_ERA_BASE[m.group(1)] + y, int(m.group(3)), int(m.group(4)))
    else:
        m = _SEIREKI_RE.search(s)
        if not m:
            return None
        ymd = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return ymd if 1 <= ymd[1] <= 12 and 1 <= ymd[2] <= 31 else None


def find_dates(text: str) -> set[tuple[int, int, int]]:
    s = unicodedata.normalize("NFKC", str(text or ""))
    out = set()
    for rx in (_WAREKI_RE, _SEIREKI_RE):
        for m in rx.finditer(s):
            d = parse_date(m.group(0))
            if d:
                out.add(d)
    return out


# --- 証拠説明書の表 ---------------------------------------------------------

def _header_cols(row: list[str]) -> dict[str, int] | None:
    norm = [_norm(c) for c in row]
    cols: dict[str, int] = {}
    for j, v in enumerate(norm):
        if v == "号証" and "kosho" not in cols:
            cols["kosho"] = j
        elif v == "標目" and "title" not in cols:
            cols["title"] = j
        elif v.startswith("作成") and ("日" in v or "年月" in v) and "date" not in cols:
            cols["date"] = j
        elif v == "作成者" and "author" not in cols:
            cols["author"] = j
    return cols if "kosho" in cols and "title" in cols else None


def rows_from_grid(grid: list[list[str]]) -> tuple[list[ScheduleRow], int]:
    """表から説明書の行を取り出す。見出し行（号証・標目）が必要。

    戻り値: (行の一覧, 号証として読めずに飛ばした行の数)。見出しがなければ ValueError。
    """
    header_i, cols = -1, None
    for i, row in enumerate(grid):
        cols = _header_cols(row)
        if cols:
            header_i = i
            break
    if cols is None:
        raise ValueError("証拠説明書の表に「号証」と「標目」の見出しが見つかりません。")

    def cell(row, key):
        j = cols.get(key)
        return row[j] if j is not None and j < len(row) else ""

    rows: list[ScheduleRow] = []
    skipped = 0
    seen = set()
    for row in grid[header_i + 1:]:
        raw = cell(row, "kosho")
        if not _norm(raw):
            continue
        k = kosho_mod.parse_kosho(raw)
        if k is None or k.key() in seen:
            skipped += 1
            continue
        seen.add(k.key())
        rows.append(ScheduleRow(index=len(rows), kosho=k, title=cell(row, "title").strip(),
                                date=parse_date(cell(row, "date")), author=cell(row, "author").strip()))
        if len(rows) >= MAX_ROWS:
            break
    return rows, skipped


def read_schedule(path: str) -> tuple[list[ScheduleRow], int]:
    """証拠説明書ファイル（xlsx/csv/docx）を読む。読み取りだけで、ファイルは変更しない。"""
    rows, skipped = rows_from_grid(read_grid(path))
    if not rows:
        raise ValueError("証拠説明書から号証の行を読み取れませんでした。")
    return rows, skipped


# --- PDF の文字 -------------------------------------------------------------

OCR_TOP_RATIO = 0.5       # 画像だけのPDFで OCR する範囲（1ページ目の上半分：表題・日付・作成者が多い）
MIN_TEXT_CHARS = 8


def pdf_text(path: str, use_ocr: bool = False) -> tuple[str, bool]:
    """先頭のページのテキスト層を読む。(文字, OCR で読んだか) を返す。

    テキスト層がほとんどなく use_ocr なら、1ページ目の上半分を OCR で読む。
    読めなければ空文字。
    """
    try:
        with pymupdf.open(path) as doc:
            if doc.needs_pass or doc.is_encrypted or doc.page_count < 1:
                return "", False
            parts = []
            for i in range(min(TEXT_PAGES, doc.page_count)):
                parts.append(doc[i].get_text())
            text = "".join(parts)[:MAX_TEXT_CHARS]
            if len(_norm(text)) >= MIN_TEXT_CHARS or not use_ocr:
                return text, False
            from ltl_prep.core import ocr
            lines = ocr.read_page(doc[0], top_ratio=OCR_TOP_RATIO)
            return "\n".join(ln.text for ln in lines)[:MAX_TEXT_CHARS], True
    except Exception:  # noqa: BLE001 — 読めないPDFは手がかりなしとして扱う
        return "", False


def _stamps_in(text: str) -> set[tuple]:
    """文字の中の号証の印（甲第3号証・甲3 など）のキー。"""
    out = set()
    for m in re.finditer(r"[甲乙丙丁]\s*[A-Za-z]?\s*第?\s*[0-9]{1,4}\s*号証(?:\s*の\s*[0-9]{1,3})?",
                         unicodedata.normalize("NFKC", text)):
        k = kosho_mod.parse_kosho(m.group(0))
        if k:
            out.add(k.key())
    return out


# --- 点数 -------------------------------------------------------------------

@dataclass(frozen=True)
class _FileInfo:
    """1つのPDFから先に取り出しておく手がかり（行ごとに作り直さないため）。"""
    kosho_key: tuple | None
    stamps: frozenset
    text_g: frozenset
    name_g: frozenset
    dates: frozenset


@dataclass(frozen=True)
class _RowInfo:
    title: str
    author: str


def _file_info(name: str, text: str) -> _FileInfo:
    stem = Path(name).stem
    fk = kosho_mod.parse_kosho(stem)
    return _FileInfo(kosho_key=fk.key() if fk else None, stamps=frozenset(_stamps_in(text)),
                     text_g=frozenset(_grams(_norm(text))), name_g=frozenset(_grams(_norm(stem))),
                     dates=frozenset(find_dates(text)))


def _row_info(row: ScheduleRow) -> _RowInfo:
    return _RowInfo(title=clean_title(row.title), author=_norm(row.author))


def _score(row: ScheduleRow, ri: _RowInfo, fi: _FileInfo) -> tuple[float, list[str]]:
    key = row.kosho.key()
    if fi.kosho_key == key:
        return 1.0, [f"ファイル名の番号が{row.label}"]
    if key in fi.stamps:
        return 1.0, [f"1ページ目に{row.label}の印"]
    reasons: list[str] = []
    score = 0.0
    if ri.title:
        c = max(containment(ri.title, fi.text_g), containment(ri.title, fi.name_g))
        if c >= 0.5:
            reasons.append(f"標目「{row.title}」が{'ほぼ' if c < 0.9 else ''}一致")
        score += W_TITLE * c
    if row.date is not None and row.date in fi.dates:
        score += W_DATE
        reasons.append("作成日が一致")
    if len(ri.author) >= 2:
        c = containment(ri.author, fi.text_g)
        if c >= 0.6:
            reasons.append(f"作成者「{row.author}」が見つかる")
        score += W_AUTHOR * c
    return min(score, 1.0), reasons


def score_pair(row: ScheduleRow, name: str, text: str) -> tuple[float, list[str]]:
    """1つのPDF（ファイル名と文字）と説明書の1行の点数（0〜1）と理由。"""
    return _score(row, _row_info(row), _file_info(name, text))


def match(rows: list[ScheduleRow], files: list[tuple[str, str]]) -> OrderEstimate:
    """rows と files（(パス, 文字) の並び）を突き合わせる。点の高い組から1対1で決める。"""
    scores: dict[tuple[int, int], tuple[float, list[str]]] = {}
    row_infos = [_row_info(r) for r in rows]
    for fi, (path, text) in enumerate(files):
        info = _file_info(Path(path).name, text)
        for ri, row in enumerate(rows):
            scores[(fi, ri)] = _score(row, row_infos[ri], info)
    order = sorted(scores.items(), key=lambda kv: (-kv[1][0], kv[0][1], kv[0][0]))
    file_to_row: dict[int, int] = {}
    used_rows: set[int] = set()
    for (fi, ri), (s, _) in order:
        if s < MIN_SCORE:
            break
        if fi in file_to_row or ri in used_rows:
            continue
        file_to_row[fi] = ri
        used_rows.add(ri)

    hints_by_row: dict[int, OrderHint] = {}
    leftovers: list[OrderHint] = []
    for fi, (path, _text) in enumerate(files):
        ri = file_to_row.get(fi)
        if ri is None:
            leftovers.append(OrderHint(path=path, row=None, score=0.0, level=NONE,
                                       reasons=("証拠説明書の行が見つかりません",)))
            continue
        s, reasons = scores[(fi, ri)]
        second = max((scores[(fi, r)][0] for r in range(len(rows)) if r != ri), default=0.0)
        hints_by_row[ri] = OrderHint(path=path, row=rows[ri], score=round(s, 2),
                                     level=_level(s, s - second), reasons=tuple(reasons))
    hints = [hints_by_row[ri] for ri in sorted(hints_by_row)] + leftovers
    missing = [rows[ri] for ri in range(len(rows)) if ri not in used_rows]
    return OrderEstimate(hints=hints, missing_rows=missing)


def _level(score: float, margin: float) -> str:
    if score >= 0.99 or (score >= 0.6 and margin >= 0.2):
        return HIGH
    if score >= 0.4 and margin >= 0.1:
        return MID
    return LOW


def estimate_order(schedule_path: str, pdf_paths: list[str], progress=None,
                   use_ocr: bool | None = None) -> OrderEstimate:
    """証拠説明書とPDFを読んで突き合わせる。どちらのファイルも変更しない。

    use_ocr: テキスト層のないPDFを OCR で読むか。None ならモデルがあるときだけ読む。
    """
    rows, skipped = read_schedule(schedule_path)
    if use_ocr is None:
        from ltl_prep.core import ocr
        use_ocr = ocr.available()
    if len(pdf_paths) > MAX_FILES:
        raise ValueError(f"PDFが多すぎます（{MAX_FILES}件まで）。")
    files = []
    ocr_count = 0
    total = len(pdf_paths)
    for i, p in enumerate(pdf_paths):
        if progress is not None:
            progress(i, total)
        text, by_ocr = pdf_text(str(p), use_ocr)
        files.append((str(p), text))
        if by_ocr:
            ocr_count += 1
    if progress is not None:
        progress(total, total)
    est = match(rows, files)
    est.skipped_cells = skipped
    est.ocr_files = ocr_count
    return est


# --- 番号付与の画面へ渡す形 ------------------------------------------------------

@dataclass
class OrderPlan:
    entries: list[dict]           # 上から順に {"path", "branch"}（番号付与の画面の並び）
    prefix: str                   # 種別（甲・乙・乙A など）
    start: int                    # 開始番号
    warnings: list[str] = field(default_factory=list)


def plan_from_estimate(est: OrderEstimate) -> OrderPlan:
    """候補の並びを、番号付与の画面の並び・枝番・種別・開始番号にする。

    番号付与は「上から順に振る」ので、説明書の番号が飛んでいると番号がずれる。その場合は
    warnings に書く（並びは説明書の順のまま）。
    """
    matched = [h for h in est.hints if h.row is not None]
    entries: list[dict] = []
    warnings: list[str] = []
    if not matched:
        return OrderPlan(entries=[{"path": h.path, "branch": False} for h in est.hints],
                         prefix="甲", start=1, warnings=["証拠説明書と合うPDFがありませんでした。"])
    first = matched[0].row.kosho
    prefix = first.seibetsu + first.kigou
    if any((h.row.kosho.seibetsu + h.row.kosho.kigou) != prefix for h in matched):
        warnings.append(f"種別が混ざっています。{prefix}として番号を振ります。")
    prev_main = None
    expected = first.number
    for h in matched:
        k = h.row.kosho
        branch = k.branch is not None and prev_main == k.number
        if not branch:
            if k.number != expected:
                warnings.append(f"{k.label()}の前で番号が飛んでいます。番号は並び順で振るため、ここから番号がずれます。")
                expected = k.number
            expected += 1
        prev_main = k.number
        entries.append({"path": h.path, "branch": branch})
    leftovers = [h for h in est.hints if h.row is None]
    if leftovers:
        warnings.append(f"証拠説明書の行が見つからないPDFが{len(leftovers)}件あります（一覧の最後に置きました）。")
    entries += [{"path": h.path, "branch": False} for h in leftovers]
    return OrderPlan(entries=entries, prefix=prefix, start=first.number, warnings=warnings)
