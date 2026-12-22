"""PDFに入っている JavaScript・自動の動作を見つける・消す。"""
from __future__ import annotations

import re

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


def active_content(doc) -> list[tuple[int, str]]:
    """JavaScript・自動の動作として消す (xref, キー) の一覧。
    - /AA（ページ・注釈・入力欄などを開いた・閉じた・触ったときに自動で動くもの）はすべて
    - 文書の /Names の /JavaScript（開いたときに読み込まれるスクリプト）
    - 文書を開いたときの /OpenAction（ページへ移動するだけのものは残す）
    - リンクなどを押したときの /A・続きの /Next のうち、JavaScript と外部プログラムの起動
    - 上のどれにも当てはまらない所に書かれた JavaScript と外部プログラムの起動（キーは ""）
    ページ・注釈・添付ファイルそのものには触らない。
    """
    found: list[tuple[int, str]] = []
    cat = doc.pdf_catalog()
    for xref in range(1, doc.xref_length()):
        try:
            keys = doc.xref_get_keys(xref)
        except Exception:  # noqa: BLE001 — 辞書でないもの・壊れたものは飛ばす
            continue
        if not doc.xref_is_stream(xref) and _RISKY_ACTION.search(doc.xref_object(xref, compressed=True)):
            found.append((xref, ""))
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


def remove_active_content(doc) -> None:
    """JavaScript・自動の動作を消す（キーの値を null にする。PDFでは書いていないのと同じ扱い。
    使われなくなった中身は保存時に捨てる）。"""
    found = active_content(doc)
    for xref, key in found:
        if key:
            doc.xref_set_key(xref, key, "null")
    for xref in {x for x, key in found if not key}:   # 残りは、何もしない動作に置き換える
        doc.update_object(xref, _RISKY_ACTION.sub("/S/None", doc.xref_object(xref, compressed=True)))
