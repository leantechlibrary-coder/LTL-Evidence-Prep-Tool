"""証拠説明書の下書きを、AIを使わずPCの中だけで作る（ローカル推定）。

各PDFの1ページ目の文字（テキスト層。なければローカルOCR）から、
標目・作成年月日・作成者・立証趣旨の下書きを推定する。通信はしない。

方針:
  - 分からない欄は空のままにする（あてずっぽうで埋めない）。
  - 推定した欄ごとに「確か」かどうかを返す。画面では確かでない欄を黄色にして、人が確かめる。
  - 作成者はAIより外れやすい。手入力の手間を減らす下書きという位置づけ。

推定の考え方:
  標目   … ページ上部の短い行のうち、表題語（契約書・領収書など）を含むもの、または周りより大きな文字。
            宛名（御中・様）・会社名・日付・号証の印・ページ番号の行は除く。
  作成日 … ページの日付のうち、上部の右寄りにあるもの（発行日の定位置）を優先。なければ最初の日付。
  作成者 … 会社・事務所などの名前の行（御中・様・殿の付く宛名は除く）。日付の近く・右寄り・下部の署名欄を優先。
            メールは「差出人」「From」の行。
  立証趣旨 … 標目の種類から決まった言い方（例：領収書 → 支払の事実）。種類が分からなければ空。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

MIN_TEXT_CHARS = 8
TITLE_ZONE = 0.40          # 標目を探す上部の割合
TITLE_MAX_CHARS = 30
TITLE_SIZE_RATIO = 1.3
MAX_LINES = 400

# 表題語 → 立証趣旨（体言止め）。長いものから順に当てる
TITLE_PURPOSE = (
    ("金銭消費貸借契約書", "金銭消費貸借契約の成立"),
    ("業務委託契約書", "業務委託契約の成立"),
    ("賃貸借契約書", "賃貸借契約の成立"),
    ("売買契約書", "売買契約の成立"),
    ("雇用契約書", "雇用契約の成立"),
    ("労働条件通知書", "労働条件の内容"),
    ("契約書", "契約の成立"),
    ("合意書", "合意の成立"),
    ("覚書", "合意の内容"),
    ("念書", "約束の存在"),
    ("誓約書", "誓約の存在"),
    ("確認書", "確認の事実"),
    ("領収書", "支払の事実"),
    ("領収証", "支払の事実"),
    ("請求書", "請求の事実"),
    ("見積書", "見積の内容"),
    ("納品書", "納品の事実"),
    ("注文書", "注文の事実"),
    ("発注書", "発注の事実"),
    ("注文請書", "受注の事実"),
    ("内容証明", "通知の事実"),
    ("催告書", "催告の事実"),
    ("通知書", "通知の事実"),
    ("回答書", "回答の内容"),
    ("陳述書", "陳述の内容"),
    ("報告書", "報告の内容"),
    ("議事録", "会議の内容"),
    ("診断書", "診断の内容"),
    ("意見書", "意見の内容"),
    ("鑑定書", "鑑定の内容"),
    ("証明書", "証明の内容"),
    ("登記事項証明書", "登記の内容"),
    ("全部事項証明書", "登記の内容"),
    ("住民票", "住民登録の内容"),
    ("戸籍", "身分関係"),
    ("委任状", "委任の事実"),
    ("給与明細", "給与の支払"),
    ("源泉徴収票", "所得の内容"),
    ("明細書", "取引の内容"),
    ("計算書", "計算の内容"),
    ("申込書", "申込の事実"),
    ("申請書", "申請の事実"),
)
TITLE_WORDS = tuple(sorted({w for w, _ in TITLE_PURPOSE} | {
    "通帳", "取引履歴", "議事録", "定款", "規程", "規則", "就業規則", "タイムカード", "出勤簿",
    "写真撮影報告書", "図面", "公正証書", "判決", "決定", "調書", "訴状", "答弁書", "準備書面",
    "お知らせ", "ご案内", "案内", "企画書", "提案書", "仕様書", "保険証券",
}, key=len, reverse=True))

_ORG_RE = re.compile(
    r"(株式会社|有限会社|合同会社|合資会社|合名会社|一般社団法人|公益社団法人|一般財団法人|公益財団法人|"
    r"社会福祉法人|医療法人|学校法人|特定非営利活動法人|NPO法人|法律事務所|司法書士事務所|税理士事務所|"
    r"事務所|銀行|信用金庫|信用組合|保険|病院|医院|クリニック|市役所|区役所|町役場|村役場|"
    r"税務署|法務局|裁判所|組合|協会|(?:都|道|府|県|市|区|町|村)(?:庁|長)|㈱|㈲|\(株\)|\(有\))")
_ADDRESSEE_RE = re.compile(r"(御中|様|殿|各位)\s*$")
_MAIL_FROM_RE = re.compile(r"^(差出人|送信者|From)\s*[:：]\s*(.+)$", re.IGNORECASE)
_PARTY_RE = re.compile(r"^(甲|乙|丙)\s*[:：]?\s*(?!\()(.+)$")
_MAIL_HEAD_RE = re.compile(r"^(件名|差出人|宛先|送信者|送信日時|日時|Subject|From|To|Date|Cc)\s*[:：]", re.IGNORECASE)
_STAMP_RE = re.compile(r"^[甲乙丙丁][A-Z]?第?[0-9]{1,4}(号証)?([のー\-][0-9]{1,3})?$")
_PAGENO_RE = re.compile(r"^[-－ー]?\s*[0-9]{1,3}\s*[-－ー]?$|^[0-9]{1,3}\s*/\s*[0-9]{1,3}$")
_WAREKI_RE = re.compile(r"(令和|平成|昭和|R|H|S)\s*([0-9]{1,2}|元)\s*[年.\-/]\s*([0-9]{1,2})\s*[月.\-/]\s*([0-9]{1,2})\s*日?")
_SEIREKI_RE = re.compile(r"((?:19|20)[0-9]{2})\s*[年.\-/]\s*([0-9]{1,2})\s*[月.\-/]\s*([0-9]{1,2})\s*日?")
_ERA_BASE = {"令和": 2018, "R": 2018, "平成": 1988, "H": 1988, "昭和": 1925, "S": 1925}
_SPACE_NEAR_CJK = re.compile(r"(?<=[^\x00-\x7F])\s+|\s+(?=[^\x00-\x7F])")
# OCR は数字の間に空白を入れることがある（「1 2月」「2 0 2 4 / 3 / 2 2」）。時刻（10:15）の前は詰めない
_SPACE_IN_NUMBER = re.compile(r"(?<=[0-9/.\-])\s+(?=[0-9/.\-年月日])(?![0-9]{1,2}[:：])")
# OCR が出しがちな異体字・記号を、よく使う字にそろえる
_OCR_VARIANTS = str.maketrans({"產": "産"})   # 人名に使う異体字（髙・﨑など）はそろえない
_DASH_IN_CJK = re.compile(r"(?<=[\u4e00-\u9fff])[—―‐-](?=[\u4e00-\u9fff])")
OCR_JOIN_GAP = 1.5         # 同じ高さで、この文字数分（箱の高さ×）より近い OCR の箱はつなげる


@dataclass(frozen=True)
class Line:
    text: str          # NFKC にそろえ、日本語の間の空白を除いたもの
    x0: float          # ページの幅・高さに対する割合（0〜1）
    y0: float
    x1: float
    y1: float
    size: float        # 文字の大きさ（ポイント。OCR は箱の高さからの見積もり）


@dataclass
class Draft:
    """1つのPDFの下書き。空の欄は「分からない」。sure に入っている欄は確か。"""
    title: str = ""
    date: str = ""         # 2024年3月15日 の形（書き出すときに和暦にする）
    author: str = ""
    purpose: str = ""
    sure: set[str] = field(default_factory=set)
    by_ocr: bool = False

    def fields(self) -> dict[str, str]:
        return {"title": self.title, "date": self.date, "author": self.author, "purpose": self.purpose}


def _clean(text: str) -> str:
    t = unicodedata.normalize("NFKC", text)
    t = _SPACE_NEAR_CJK.sub("", t)
    return re.sub(r"\s+", " ", t).strip()


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


# --- 文字を取り出す --------------------------------------------------------------

def text_lines(page) -> list[Line]:
    """テキスト層の行（見た目の向き・位置で）。"""
    rect = page.rect
    w, h = rect.width or 1.0, rect.height or 1.0
    mat = page.rotation_matrix
    out = []
    for block in page.get_text("dict", flags=0).get("blocks", ()):
        for line in block.get("lines", ()):
            spans = line.get("spans", ())
            t = _clean("".join(sp.get("text", "") for sp in spans))
            if not t:
                continue
            r = pymupdf.Rect(line["bbox"]) * mat
            size = max((sp.get("size", 0.0) for sp in spans), default=0.0)
            out.append(Line(t, r.x0 / w, r.y0 / h, r.x1 / w, r.y1 / h, float(size)))
    out.sort(key=lambda ln: (round(ln.y0 * 200), ln.x0))
    return out[:MAX_LINES]


def _ocr_text(text: str) -> str:
    t = _clean(text).translate(_OCR_VARIANTS)
    t = _DASH_IN_CJK.sub("一", t)   # 「鈴木—郎」→「鈴木一郎」
    return _SPACE_IN_NUMBER.sub("", t)


def _join_boxes(boxes: list[tuple[str, float, float, float, float]]):
    """OCR が1行を2つの箱に分けたもの（「医療法人社団青葉会」「青葉クリニック」）をつなげる。"""
    boxes = sorted(boxes, key=lambda b: b[1])   # 左から順に、右へつなげる
    out: list[list] = []
    for t, x0, y0, x1, y1 in boxes:
        hgt = y1 - y0
        for o in out:
            oh = o[4] - o[2]
            same_row = abs((o[2] + o[4]) / 2 - (y0 + y1) / 2) < min(hgt, oh) * 0.4
            if same_row and -min(hgt, oh) <= x0 - o[3] < max(hgt, oh) * OCR_JOIN_GAP:
                o[0] += " " + t
                o[3], o[2], o[4] = x1, min(o[2], y0), max(o[4], y1)
                break
        else:
            out.append([t, x0, y0, x1, y1])
    return out


def ocr_lines(page) -> list[Line]:
    from ltl_prep.core import ocr
    rect = page.rect
    w, h = rect.width or 1.0, rect.height or 1.0
    boxes = [(ln.text, *ln.rect) for ln in ocr.read_page(page, top_ratio=1.0)
             if not ln.vertical]   # 縦書きは読み違いが多いので使わない
    out = [Line(_ocr_text(t), x0 / w, y0 / h, x1 / w, y1 / h, (y1 - y0) * 0.8)
           for t, x0, y0, x1, y1 in _join_boxes(boxes)]
    out.sort(key=lambda ln: (round(ln.y0 * 200), ln.x0))
    return out[:MAX_LINES]


def first_page_lines(path: str, use_ocr: bool) -> tuple[list[Line], bool]:
    """1ページ目の行と、OCR で読んだかどうか。読めないPDFは ValueError。"""
    with pymupdf.open(path) as doc:
        if doc.needs_pass or doc.is_encrypted:
            raise ValueError("パスワードで保護されたPDFのため読み取れません。")
        if doc.page_count == 0:
            raise ValueError("ページがないPDFです。")
        page = doc[0]
        lines = text_lines(page)
        if sum(len(_compact(ln.text)) for ln in lines) >= MIN_TEXT_CHARS or not use_ocr:
            return lines, False
        return ocr_lines(page), True


# --- 推定 ------------------------------------------------------------------------

def _dates_in(text: str) -> list[tuple[int, int, int]]:
    out = []
    for rx, wareki in ((_WAREKI_RE, True), (_SEIREKI_RE, False)):
        for m in rx.finditer(text):
            if wareki:
                y = 1 if m.group(2) == "元" else int(m.group(2))
                ymd = (_ERA_BASE[m.group(1)] + y, int(m.group(3)), int(m.group(4)))
            else:
                ymd = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if 1 <= ymd[1] <= 12 and 1 <= ymd[2] <= 31:
                out.append(ymd)
    return out


def _is_noise(t: str) -> bool:
    c = _compact(t)
    return bool(_STAMP_RE.match(c) or _PAGENO_RE.match(c) or _dates_in(t) or _ADDRESSEE_RE.search(t)
                or _MAIL_HEAD_RE.match(t))


def guess_title(lines: list[Line]) -> tuple[str, bool]:
    sizes = sorted(ln.size for ln in lines if ln.size > 0)
    body = sizes[len(sizes) // 2] if sizes else 0.0
    best, best_score, best_sure = "", 0.0, False
    for ln in lines:
        if ln.y0 > TITLE_ZONE:
            continue
        c = _compact(ln.text)
        if not 2 <= len(c) <= TITLE_MAX_CHARS or _is_noise(ln.text) or _ORG_RE.search(c):
            continue
        word = next((w for w in TITLE_WORDS if w in c), "")
        big = body > 0 and ln.size >= body * TITLE_SIZE_RATIO
        centered = abs((ln.x0 + ln.x1) / 2 - 0.5) < 0.15
        score = (2.0 if word else 0.0) + (1.5 if big else 0.0) + (0.5 if centered else 0.0) - ln.y0
        if (word or big) and score > best_score:
            best, best_score, best_sure = c, score, bool(word and (big or centered))
    return best, best_sure


def guess_date(lines: list[Line]) -> tuple[str, bool]:
    found = []
    for ln in lines:
        for ymd in _dates_in(ln.text):
            found.append((ymd, ln))
    if not found:
        return "", False
    top_right = [f for f in found if f[1].y0 < 0.35 and f[1].x0 > 0.45]
    (y, m, d), _ln = (top_right or found)[0]
    distinct = {f[0] for f in found}
    return f"{y}年{m}月{d}日", bool(top_right) or len(distinct) == 1


def guess_author(lines: list[Line]) -> tuple[str, bool]:
    for ln in lines:
        m = _MAIL_FROM_RE.match(ln.text)
        if m:
            name = re.sub(r"\s*<[^<>]*>?\s*$", "", m.group(2)).strip()
            return name[:60], bool(name)
    parties = []   # 契約書の末尾の「甲 ○○株式会社」「乙 ××」は両者を作成者にする
    for ln in lines:
        m = _PARTY_RE.match(ln.text)
        if m and _ORG_RE.search(_compact(m.group(2))) and ln.y0 > 0.3:
            parties.append(re.sub(r"\s*(印|㊞)$", "", m.group(2)).strip())
    if len(parties) >= 2:
        return "・".join(dict.fromkeys(parties)), False
    date_lines = [ln for ln in lines if _dates_in(ln.text)]
    cands = []
    for i, ln in enumerate(lines):
        c = _compact(ln.text)
        if not _ORG_RE.search(c) or _ADDRESSEE_RE.search(ln.text) or len(c) > 40:
            continue
        if i + 1 < len(lines) and _ADDRESSEE_RE.fullmatch(_compact(lines[i + 1].text) or "x"):
            continue   # 次の行が「御中」だけ（宛名）
        score = 0.0
        if ln.x0 > 0.45:
            score += 1.0                                  # 右寄り（差出人の定位置）
        if any(abs(ln.y0 - d.y0) < 0.08 for d in date_lines):
            score += 1.0                                  # 日付の近く
        if ln.y0 > 0.6:
            score += 0.5                                  # 下部の署名欄
        if ln.y0 < 0.12 and ln.x0 < 0.3:
            score -= 1.0                                  # 左上は宛名のことが多い
        name = re.sub(r"^(発行者|作成者|差出人|甲|乙|貸主|借主|売主|買主)\s*[:：]?\s*", "", ln.text).strip()
        name = re.sub(r"\s*(印|㊞)$", "", name)
        cands.append((score, name))
    if not cands:
        return "", False
    cands.sort(key=lambda x: -x[0])
    sure = cands[0][0] >= 1.5 and (len(cands) == 1 or cands[0][0] - cands[1][0] >= 1.0)
    return cands[0][1], sure


def guess_purpose(title: str) -> str:
    for word, purpose in TITLE_PURPOSE:
        if word in title:
            return purpose
    return ""


def draft_from_lines(lines: list[Line]) -> Draft:
    d = Draft()
    d.title, t_sure = guess_title(lines)
    d.date, dt_sure = guess_date(lines)
    d.author, a_sure = guess_author(lines)
    d.purpose = guess_purpose(d.title)
    for key, ok in (("title", t_sure), ("date", dt_sure), ("author", a_sure)):
        if ok and getattr(d, key):
            d.sure.add(key)
    if d.purpose and "title" in d.sure:
        d.sure.add("purpose")
    return d


def draft_pdf(path: str, use_ocr: bool | None = None) -> Draft:
    """1つのPDFの下書きを作る。元のPDFは変更しない。読めないPDFは ValueError。"""
    if use_ocr is None:
        from ltl_prep.core import ocr
        use_ocr = ocr.available()
    lines, by_ocr = first_page_lines(str(Path(path)), use_ocr)
    d = draft_from_lines(lines)
    d.by_ocr = by_ocr
    if by_ocr:
        d.sure.clear()   # OCR で読んだ欄は、確かそうでも人に確かめてもらう
    return d


@dataclass
class DraftResult:
    path: str
    draft: Draft | None
    error: str = ""


def draft_many(paths: list[str], progress=None, should_stop=lambda: False) -> list[DraftResult]:
    """複数のPDFの下書き。1件の失敗では止めない。"""
    out = []
    total = len(paths)
    for i, p in enumerate(paths):
        if should_stop():
            break
        if progress is not None:
            progress(i, total)
        try:
            out.append(DraftResult(p, draft_pdf(p)))
        except ValueError as exc:
            out.append(DraftResult(p, None, str(exc)))
        except Exception:  # noqa: BLE001 — 想定外の失敗は中身を出さない
            out.append(DraftResult(p, None, "読み取れませんでした"))
    if progress is not None:
        progress(total, total)
    return out
