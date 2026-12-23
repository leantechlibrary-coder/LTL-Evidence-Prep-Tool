"""読み取った文字を整える：空白の詰め、OCR がよく間違える字の直し。"""
from __future__ import annotations

import re
import unicodedata

_SPACE_NEAR_CJK = re.compile(r"(?<=[^\x00-\x7F])\s+|\s+(?=[^\x00-\x7F])")
# OCR は数字の間に空白を入れることがある（「1 2月」「2 0 2 4 / 3 / 2 2」）。時刻（10:15）の前は詰めない
_SPACE_IN_NUMBER = re.compile(r"(?<=[0-9/.\-])\s+(?=[0-9/.\-年月日])(?![0-9]{1,2}[:：])")
# OCR が今の字を読み違えて出しがちな旧字を、今の字にそろえる（日本語にない字は core/ocr.py が出さない）。
# 人名でよく使う異体字（髙・﨑・澤・廣・溫など）はそろえない。樣・錄・徵は人名にもあるが、
# 「様」「録音」「徴収」の読み違いの方がずっと多いのでそろえる
_OCR_VARIANTS = str.maketrans("樣產錄徵擊渴揭晚圈剩顏騷犧搜陷壤髮",
                              "様産録徴撃渇掲晩圏剰顔騒犠捜陥壌髪")
_DASH_IN_CJK = re.compile(r"(?<=[\u4e00-\u9fff])[—―‐-](?=[\u4e00-\u9fff])")


def clean(text: str) -> str:
    """NFKC にそろえ、日本語の文字に接する空白を除く。"""
    t = unicodedata.normalize("NFKC", text)
    t = _SPACE_NEAR_CJK.sub("", t)
    return re.sub(r"\s+", " ", t).strip()


def compact(text: str) -> str:
    """空白をすべて除く。"""
    return re.sub(r"\s+", "", text)


def ocr_text(text: str) -> str:
    """OCR で読んだ1行を整える。"""
    t = clean(text).translate(_OCR_VARIANTS)
    t = _DASH_IN_CJK.sub("一", t)   # 「鈴木—郎」→「鈴木一郎」
    t = _SPACE_IN_NUMBER.sub("", t)
    return fix_confusions(t)


# --- OCR の読み違いの補正（文脈を見て直す） ----------------------------------------

def _char_kind(c: str) -> str:
    if not c:
        return ""
    o = ord(c)
    if 0x30A1 <= o <= 0x30FA or c == "ー":
        return "kata"
    if 0x3041 <= o <= 0x3096:
        return "hira"
    if 0x4E00 <= o <= 0x9FFF or c in "々〆":
        return "kanji"
    if c.isdigit() and c.isascii():
        return "digit"
    if c.isascii() and c.isalpha():
        return "alpha"
    return "other"


# 読み違いの組：(カタカナの間, 漢字の間, 数字の間)。None は直さない
_CONFUSIONS = {}
for _kata, _kanji in (("ロ", "口"), ("ニ", "二"), ("エ", "工"), ("カ", "力"), ("タ", "夕"), ("ハ", "八"), ("ト", "卜")):
    _CONFUSIONS[_kata] = (_kata, _kanji, None)
    _CONFUSIONS[_kanji] = (_kata, _kanji, None)
for _c in "ー一―‐":
    _CONFUSIONS[_c] = ("ー", "一", "-")
_CONFUSIONS["-"] = ("ー", None, None)
for _c in "Oo〇":
    _CONFUSIONS[_c] = (None, None, "0")
for _c in "lI｜|":
    _CONFUSIONS[_c] = (None, None, "1")
_HIRA_FIX = {"<": "く", "L": "し"}
_ORG_WORDS = ("株式会社", "有限会社", "合同会社", "合資会社", "合名会社", "一般社団法人", "公益社団法人",
              "一般財団法人", "公益財団法人", "社会福祉法人", "医療法人", "学校法人", "法律事務所")


def fix_confusions(text: str) -> str:
    """OCR がよく間違える字（ロ/口、ー/一、O/0 など）を、前後の字の種類を見て直す。

    前後の両方が同じ種類のときだけ直す（片方だけなら直さない。人名・社名を壊さないため）。
    法人格の語（株式会杜 → 株式会社）は、同じ長さで1文字だけ違う並びを直す。
    """
    chars = list(text)
    for i in range(len(chars)):
        c = chars[i]
        if c not in _CONFUSIONS and c not in _HIRA_FIX:
            continue
        prev_k = _char_kind(chars[i - 1]) if i > 0 else ""
        next_k = _char_kind(chars[i + 1]) if i + 1 < len(chars) else ""
        prev_k, next_k = prev_k or next_k, next_k or prev_k   # 端の字は、片側だけで決める
        if prev_k != next_k or not prev_k:
            continue
        if prev_k == "hira" and c in _HIRA_FIX:
            chars[i] = _HIRA_FIX[c]
            continue
        rule = _CONFUSIONS.get(c)
        if not rule:
            continue
        kata, kanji, digit = rule
        if prev_k == "kata" and kata:
            chars[i] = kata
        elif prev_k == "kanji" and kanji:
            # 漢数字の「一」は、前後が漢字でも直さない字（人口・山口 のような正しい語を壊さない）
            chars[i] = kanji
        elif prev_k == "digit" and digit:
            chars[i] = digit
    t = "".join(chars)
    # 長音：カタカナの直後の「一」「―」は長音（「サ一ビス」）。前だけ見る（後ろが記号でも）
    t = re.sub(r"(?<=[ァ-ヺ])[一―‐](?=[ァ-ヺ]|$|\s)", "ー", t)
    for word in _ORG_WORDS:
        for m in re.finditer(r"(?=(.{%d}))" % len(word), t):
            seg = m.group(1)
            if sum(a != b for a, b in zip(seg, word)) == 1 and (seg[-2:] != word[-2:] or seg[:2] == word[:2]):
                t = t.replace(seg, word, 1)
    return t
