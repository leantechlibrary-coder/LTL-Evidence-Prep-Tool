"""
号証番号の解析とファイル名の生成（移植元: LTL-Evidence-Filename-Tool core.py）

号証キー: (種別, 記号, 本番号, 枝番)
  - 種別: 甲乙丙丁
  - 記号: "" または A..Z（乙A 等。被告複数時。種別=甲と同等に扱う）
  - 本番号: int
  - 枝番: int または None

出力(mints正規形):
  甲005 標目.pdf / 乙A001 標目.pdf / 甲003-1 標目.pdf / 乙A001-1 標目.pdf
  （本番号は半角3桁ゼロ埋め、記号は種別直後、枝番は半角ハイフン）

設計:
  - 連番を仮定せず突き合わせのみ（追加提出対応）
  - 出力名は毎回テンプレから正規生成 → 二重リネームは構造的に発生しない
  - 読みは緩く（全角・枝番区切りゆらぎ吸収）、書きは正規形に潰す
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ltl_prep.core.safepath import sanitize_component

# 全角英数字 → 半角（英数字のみ。かな・漢字・約物は保持）
_FW_ALNUM: dict[int, int] = {}
for _i in range(10):
    _FW_ALNUM[ord("０") + _i] = ord("0") + _i
for _i in range(26):
    _FW_ALNUM[ord("Ａ") + _i] = ord("A") + _i
    _FW_ALNUM[ord("ａ") + _i] = ord("a") + _i


def normalize_alnum(text: str) -> str:
    """全角の英数字だけを半角化する（種別漢字・かな・約物は保持）。"""
    return str(text).translate(_FW_ALNUM)


# 枝番区切りのゆらぎ: ハイフン各種 / 長音（半角の「ｰ」も）/ の。'-' は先頭に置く。
# 全角・半角どちらで書いても、書き出すときは半角の「-」にそろえる。
BRANCH_SEP = "-ー‐‑−–—―﹣－ｰの"
_BRANCH_SEP = BRANCH_SEP
# 桁数の上限。本番号は6桁、枝番は3桁まで（Python は4300桁を超える数字を int にできず、
# 巨大な数は範囲の展開でメモリを使い切るため。レビュー M1・M2）
MAX_BRANCH_DIGITS = 3
MAX_BRANCH_SPAN = 999      # 範囲表記（甲1-1~n）で束ねる枝番の数の上限
_NUM = r"0*([0-9]{1,6})(?![0-9])"   # 本番号
# 枝番の後ろに「年」「月」「日」や「/」「.数字」が続くものは日付の一部なので枝番にしない
# （「甲1-2023年12月1日付契約書」の 2023 を枝番と読まない。レビュー M7）
_BRANCH = r"0*([0-9]{1,3})(?![0-9年月日/／]|\.[0-9]|[.．][0-9])"
# 種別 + 記号(A-Z) + (第) + 本番号 + (号証) + (枝番区切り + 枝番)
_KOSHO_RE = re.compile(
    r"^\s*([甲乙丙丁])\s*([A-Za-z]?)\s*(?:第)?\s*" + _NUM + r"\s*(?:号証)?"
    r"(?:\s*[" + _BRANCH_SEP + r"]\s*" + _BRANCH + r")?"
)
# 範囲枝番（甲001-1~20 等）は未対応。検出したら拾わない。
# 範囲の「~」のゆらぎ（半角・全角・波ダッシュ・数学のチルダ）。書き出すときは半角の「~」にそろえる。
_RANGE_MARK = ("~", "〜", "～", "∼", "⁓")
RANGE_CHARS = "".join(_RANGE_MARK)
# 範囲表記の判定: 先頭号証トークンの直後（空白のみ挟んで）に範囲マークが続くか。
# 標目内のチルダ（甲005 …令和5年～6年…）は別テキストを挟むのでここに該当しない。
_RANGE_AFTER_TOKEN = re.compile(r"^\s*[" + re.escape("".join(_RANGE_MARK)) + r"]")


@dataclass(frozen=True)
class Kosho:
    """号証キー。後方互換のため seibetsu, number を先頭に置く。"""
    seibetsu: str            # 甲乙丙丁
    number: int              # 本番号
    kigou: str = ""          # "" or A..Z
    branch: int | None = None  # 枝番 or None

    def key(self) -> tuple[str, str, int, int | None]:
        return (self.seibetsu, self.kigou, self.number, self.branch)

    def code(self) -> str:
        """mints正規形（甲001・乙A003-2）。"""
        base = f"{self.seibetsu}{self.kigou}{self.number:03d}"
        return base if self.branch is None else f"{base}-{self.branch}"

    def label(self) -> str:
        s = f"{self.seibetsu}{self.kigou}第{self.number}号証"
        if self.branch is not None:
            s += f"の{self.branch}"
        return s


def parse_kosho(text: str) -> Kosho | None:
    """ファイル名やテンプレの番号セルから号証キーを抽出。取れなければ None。

    全角→半角、枝番区切りゆらぎ（の/-/ー/‐/−/－）を吸収。
    範囲枝番（甲001-1~20）は未対応として None を返す（parse_range が担当）。
    範囲判定は「先頭号証トークンの直後の範囲マーク」に限定する。標目内のチルダ
    （甲005 取引明細（令和5年～6年））は号証トークンの後ろに別テキストを挟むので
    弾かれず、先頭の号証（甲005）として正しく読める。
    """
    if not text:
        return None
    norm = normalize_alnum(str(text))
    m = _KOSHO_RE.match(norm)
    if not m:
        return None
    # 先頭号証トークンの直後に範囲マークが続く＝範囲表記 → parse_range に委ねる
    if _RANGE_AFTER_TOKEN.match(norm[m.end():]):
        return None
    branch = int(m.group(4)) if m.group(4) else None
    return Kosho(
        seibetsu=m.group(1),
        number=int(m.group(3)),
        kigou=m.group(2).upper(),
        branch=branch,
    )


# 範囲表記（甲001-1~2 等）。枝番区切り＋チルダ各種。標目は号証セルに含めない前提。
_RANGE_RE = re.compile(
    r"^\s*([甲乙丙丁])\s*([A-Za-z]?)\s*(?:第)?\s*" + _NUM + r"\s*(?:号証)?"
    r"\s*[" + _BRANCH_SEP + r"]\s*0*([0-9]{1,9})(?![0-9])"      # lo 枝番
    r"\s*[" + re.escape(RANGE_CHARS) + r"]\s*0*([0-9]{0,9})(?![0-9])"                        # ~ hi 枝番（空＝開いた表記）
)


@dataclass(frozen=True)
class KoshoRange:
    """範囲表記の号証束。甲001-1~2 → seibetsu=甲, number=1, lo=1, hi=2。
    hi が None のときは開いた表記（甲001-1~）＝lo 以降の存在分をすべて束ねる。"""
    seibetsu: str
    number: int
    kigou: str = ""
    lo: int = 1
    hi: int | None = None

    def code(self) -> str:
        """mints正規形（甲001-1~2。開いた表記は 甲001-1~）。"""
        return f"{Kosho(self.seibetsu, self.number, self.kigou, self.lo).code()}~{'' if self.hi is None else self.hi}"

    @property
    def open_ended(self) -> bool:
        return self.hi is None

    @property
    def too_wide(self) -> bool:
        """束ねる枝番が多すぎる・逆順（hi < lo）・枝番が4桁以上。展開せずに要確認にする。"""
        if self.lo >= 10 ** MAX_BRANCH_DIGITS:
            return True
        if self.hi is None:
            return False
        return self.hi < self.lo or self.hi - self.lo + 1 > MAX_BRANCH_SPAN

    def branch_keys(self) -> list[tuple[str, str, int, int | None]]:
        """閉じた範囲の枝番キー列（lo..hi）。開いた表記では使わない。"""
        if self.hi is None:
            return []
        if self.too_wide:
            raise ValueError("枝番の範囲が広すぎます。")
        return [(self.seibetsu, self.kigou, self.number, b)
                for b in range(self.lo, self.hi + 1)]


def parse_range(text: str) -> KoshoRange | None:
    """範囲表記（甲001-1~2 / 甲001-1～ 等）を解釈。範囲でなければ None。"""
    if not text:
        return None
    norm = normalize_alnum(str(text))
    if not any(m in norm for m in _RANGE_MARK):
        return None
    m = _RANGE_RE.match(norm)
    if not m:
        return None
    hi_raw = m.group(5)
    return KoshoRange(
        seibetsu=m.group(1),
        number=int(m.group(3)),
        kigou=m.group(2).upper(),
        lo=int(m.group(4)),
        hi=int(hi_raw) if hi_raw else None,
    )


def parse_cell(text: str) -> "Kosho | KoshoRange | None":
    """号証セルを解釈。単独なら Kosho、範囲表記なら KoshoRange、どちらでもなければ None。"""
    k = parse_kosho(text)
    if k is not None:
        return k
    return parse_range(text)


def is_kosho_cell(text: str) -> bool:
    """単独・範囲いずれかの号証として解釈できるか（列検出・行抽出の判定用）。"""
    return parse_cell(text) is not None


def sanitize_hyoumoku(hyoumoku: str) -> str:
    """標目の禁止文字・制御文字を除去し、前後の空白と末尾のピリオドを落とす。"""
    return sanitize_component(hyoumoku)


def _with_hyoumoku(code: str, hyoumoku: str) -> str:
    h = sanitize_hyoumoku(normalize_alnum(hyoumoku))
    return f"{code} {h}.pdf" if h else f"{code}.pdf"


def build_filename(kosho: Kosho, hyoumoku: str) -> str:
    """mints正規形のファイル名を生成。標目の全角英数字は半角化。"""
    return _with_hyoumoku(kosho.code(), hyoumoku)


def build_range_filename(kr: KoshoRange, hyoumoku: str) -> str:
    """結合束のmints正規形ファイル名。範囲は半角チルダ（開いた表記は 甲001-1~）。"""
    if kr.lo == kr.hi:          # 範囲だが実質1点
        return build_filename(Kosho(kr.seibetsu, kr.number, kr.kigou, kr.lo), hyoumoku)
    return _with_hyoumoku(kr.code(), hyoumoku)
