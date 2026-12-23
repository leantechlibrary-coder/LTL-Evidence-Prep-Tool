"""日付を文字列から読む・和暦に直す（証拠説明書の下書きとAIの返答の両方で使う）。"""
from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Era:
    name: str
    abbr: str
    start: _dt.date
    end: _dt.date

    def year_of(self, y: int) -> int:
        """西暦の年 → この元号の何年か（元年は1）。"""
        return y - self.start.year + 1


# 新しい順。昭和より前は扱わない
ERAS = (Era("令和", "R", _dt.date(2019, 5, 1), _dt.date.max),
        Era("平成", "H", _dt.date(1989, 1, 8), _dt.date(2019, 4, 30)),
        Era("昭和", "S", _dt.date(1926, 12, 25), _dt.date(1989, 1, 7)))
_ERA_BY_NAME = {key: era for era in ERAS for key in (era.name, era.abbr)}

_WAREKI_RE = re.compile(r"(令和|平成|昭和|R|H|S)\s*([0-9]{1,2}|元)\s*[年.\-/]\s*([0-9]{1,2})\s*[月.\-/]\s*([0-9]{1,2})\s*日?")
# 日の後ろに時刻がくっついたもの（「2024/8/110:15」）は、時刻の前で日を切る
_SEIREKI_RE = re.compile(r"((?:19|20)[0-9]{2})\s*[年.\-/]\s*([0-9]{1,2})\s*[月.\-/]\s*"
                         r"([0-9]{1,2}?)(?=[0-9]{1,2}[:：][0-9]{2}|[^0-9]|$)\s*日?")
# 日のない日付（令和6年3月吉日・令和6年3月　日・2024年3月）
_WAREKI_MONTH_RE = re.compile(r"(令和|平成|昭和)\s*([0-9]{1,2}|元)\s*年\s*([0-9]{1,2})\s*月(?!\s*[0-9])\s*(吉日|日)?")
_SEIREKI_MONTH_RE = re.compile(r"((?:19|20)[0-9]{2})\s*年\s*([0-9]{1,2})\s*月(?!\s*[0-9])\s*(吉日|日)?")
# 漢数字（年・月・日の直前の並びだけを直す。「第三十一条」は直さない）
_KANJI_NUM_RE = re.compile(r"([〇零一二三四五六七八九十百千]+)(?=\s*[年月日])")
_KANJI_DIGIT = {c: i for i, c in enumerate("〇一二三四五六七八九")}
_KANJI_DIGIT["零"] = 0


# --- 和暦に直す ---------------------------------------------------------------------

def _era_of(day: _dt.date) -> Era | None:
    return next((era for era in ERAS if day >= era.start), None)


def _parse_ymd(text: str) -> _dt.date | None:
    """「2024年3月15日」を読む。違う形・存在しない日付（2月30日など）は None。"""
    m = re.fullmatch(r"\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*", text or "")
    try:
        return _dt.date(*map(int, m.groups())) if m else None
    except ValueError:
        return None


def to_wareki(date_str: str) -> str:
    """「2024年3月15日」→「R6.3.15」。令和・平成・昭和に対応。

    読めない文字列・存在しない日付（2月30日など）・昭和より前は、そのまま返す。
    """
    d = _parse_ymd(date_str)
    era = _era_of(d) if d else None
    return f"{era.abbr}{era.year_of(d.year)}.{d.month}.{d.day}" if era else date_str


def wareki_long(date_str: str) -> str:
    """「2024年3月15日」→「令和6年3月15日」。読めなければ空、昭和より前はそのまま返す。"""
    d = _parse_ymd(date_str)
    if d is None:
        return ""
    era = _era_of(d)
    if era is None:
        return date_str
    n = era.year_of(d.year)
    return f"{era.name}{'元' if n == 1 else n}年{d.month}月{d.day}日"


def to_wareki_month(y: int, m: int) -> str:
    """2024, 3 → R6.3（備考の「頃作成」用）。"""
    era = _era_of(_dt.date(y, m, 28))
    return f"{era.abbr}{era.year_of(y)}.{m}" if era else f"{y}.{m}"


# --- 文字列から日付を探す ------------------------------------------------------------

def _kanji_to_int(s: str) -> int | None:
    if not s:
        return None
    if not any(c in "十百千" for c in s):
        try:
            return int("".join(str(_KANJI_DIGIT[c]) for c in s))
        except KeyError:
            return None
    total, cur = 0, 0
    for c in s:
        if c in _KANJI_DIGIT:
            cur = _KANJI_DIGIT[c]
        elif c in "十百千":
            unit = {"十": 10, "百": 100, "千": 1000}[c]
            total += (cur or 1) * unit
            cur = 0
        else:
            return None
    return total + cur


def kanji_numerals(text: str) -> str:
    """年・月・日の直前の漢数字を算用数字にする（令和六年三月十五日 → 令和6年3月15日）。"""
    def rep(m):
        n = _kanji_to_int(m.group(1))
        return str(n) if n is not None else m.group(1)
    return _KANJI_NUM_RE.sub(rep, text)


@dataclass(frozen=True)
class FoundDate:
    y: int
    m: int
    d: int | None          # None＝月までしか分からない
    start: int
    end: int


def _valid(y: int, m: int, d: int | None, era: Era | None, today: _dt.date) -> bool:
    """あり得る日付か。未来・元号の期間の外は読み違いとして採らない。"""
    try:
        day = _dt.date(y, m, d or 1)
    except ValueError:
        return False
    if day > today:
        return False
    if era is None:
        return True
    last = _dt.date(y, m, 28) if d is None else day   # 月だけのときは、月の途中で改元していてもよい
    return era.start <= last and day <= era.end


# (形, 和暦か, 日まであるか)。日まであるものを先に当てる
_DATE_PATTERNS = ((_WAREKI_RE, True, True), (_SEIREKI_RE, False, True),
                  (_WAREKI_MONTH_RE, True, False), (_SEIREKI_MONTH_RE, False, False))


def find_dates(text: str, today: _dt.date | None = None) -> list[FoundDate]:
    """文字列の中の日付を、出てくる順に返す。"""
    today = today or _dt.date.today()
    t = kanji_numerals(text)
    out: list[FoundDate] = []
    for rx, wareki, has_day in _DATE_PATTERNS:
        for m in rx.finditer(t):
            if not has_day and any(f.d is not None and f.start <= m.start() < f.end for f in out):
                continue   # 日まで読めた日付の一部
            if wareki:
                era, n, *rest = m.groups()
                era = _ERA_BY_NAME[era]
                y = era.start.year - 1 + (1 if n == "元" else int(n))
            else:
                era = None
                y, *rest = m.groups()
                y = int(y)
            mo, d = int(rest[0]), int(rest[1]) if has_day else None
            if _valid(y, mo, d, era, today):
                out.append(FoundDate(y, mo, d, m.start(), m.end()))
    return sorted(out, key=lambda f: f.start)
