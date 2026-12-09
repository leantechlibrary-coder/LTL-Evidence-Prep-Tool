"""証拠説明書の下書き（PCの中だけ）を採点する。

  uv run python tools/eval_ocr/score.py <フォルダ> [--expected expected.csv] [--real]

欄（標目・作成日・作成者・備考）ごとに「正しい／空／誤り」を数え、劣化の条件ごとにも出す。
「確か」（黄色でない）とした欄のうち誤りだった数と、1件あたりの時間も出す。

--real は実物の束の採点用。中身（文字）は出さず、件数と時間だけを出す。正解の表は
file,title,date,author,remark の列を持つ CSV（作成日は 2024年3月15日 か R6.3.15 の形）。
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
import time
import unicodedata
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from ltl_prep.core import schedule_local as sl  # noqa: E402

FIELDS = ("title", "date", "author", "remark")
_ERA = {"R": 2018, "H": 1988, "S": 1925}


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or ""))


def _ymd(s: str) -> tuple:
    s = _norm(s)
    m = re.match(r"([RHS])(\d+)\.(\d+)\.(\d+)", s)
    if m:
        return (_ERA[m.group(1)] + int(m.group(2)), int(m.group(3)), int(m.group(4)))
    nums = re.findall(r"\d+", s)
    return tuple(int(n) for n in nums[:3])


def judge(field: str, got: str, want: str) -> str:
    if not _norm(got):
        return "empty" if _norm(want) else "ok"
    if field == "date":
        return "ok" if _ymd(got) == _ymd(want) else "wrong"
    return "ok" if _norm(got) == _norm(want) else "wrong"


def score(folder: Path, expected: Path, real: bool = False, parties=None) -> dict:
    rows = list(csv.DictReader(expected.open(encoding="utf-8-sig")))
    total = defaultdict(lambda: defaultdict(int))
    by_cond = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    sure_wrong = defaultdict(int)
    times = []
    for row in rows:
        path = folder / row["file"]
        t0 = time.perf_counter()
        try:
            d = sl.draft_pdf(str(path), parties=parties) if parties else sl.draft_pdf(str(path))
            got = {"title": d.title, "date": d.date, "author": d.author, "remark": getattr(d, "remark", "")}
            sure = d.sure
        except Exception:  # noqa: BLE001
            got, sure = {f: "" for f in FIELDS}, set()
        times.append(time.perf_counter() - t0)
        cond = row.get("condition", "real")
        for f in FIELDS:
            if f not in row:
                continue
            v = judge(f, got[f], row[f])
            total[f][v] += 1
            by_cond[cond][f][v] += 1
            if v == "wrong" and f in sure:
                sure_wrong[f] += 1
            if v == "wrong" and not real and "-v" in sys.argv:
                print(f"  誤り {row['file']} {f}: {got[f]!r} ≠ {row[f]!r}")
    return {"n": len(rows), "total": total, "by_cond": by_cond, "sure_wrong": sure_wrong,
            "time_avg": sum(times) / max(len(times), 1), "time_max": max(times, default=0.0)}


def report(res: dict) -> str:
    out = [f"件数 {res['n']}  時間 平均 {res['time_avg']:.2f}秒 / 最大 {res['time_max']:.2f}秒"]
    out.append("欄        正しい  空  誤り  確かなのに誤り")
    for f in FIELDS:
        t = res["total"].get(f)
        if not t:
            continue
        out.append(f"{f:8s} {t['ok']:6d} {t['empty']:4d} {t['wrong']:5d} {res['sure_wrong'][f]:8d}")
    if len(res["by_cond"]) > 1:
        out.append("")
        out.append("条件ごと（正しい/件数）: " + "  ".join(FIELDS[:3]))
        for cond, fs in sorted(res["by_cond"].items()):
            n = sum(fs["title"].values())
            out.append(f"{cond:10s} " + "  ".join(f"{fs[f]['ok']}/{n}" for f in FIELDS[:3]))
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--expected")
    ap.add_argument("--real", action="store_true")
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args()
    folder = Path(a.folder)
    exp = Path(a.expected) if a.expected else folder / "expected.csv"
    print(report(score(folder, exp, real=a.real)))


if __name__ == "__main__":
    main()
