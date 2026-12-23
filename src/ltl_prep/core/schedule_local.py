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
  作成日 … 日付ごとに点数を付ける。前に「作成日」「発行日」「契約日」などがあれば加点、「支払期限」
            「生年月日」「有効期限」などがあれば減点。上部の右寄り・最終ページの署名欄の近くも加点。
            漢数字の日付（令和六年三月十五日）も読む。月までしか分からなければ1日とし、備考に「頃作成」。
  作成者 … 書類の種類ごとの取り方（陳述書の署名・診断書の医師・登記の法務局など）を先に試し、
            なければ会社・事務所などの名前の行（宛名は除く）。メールは「差出人」「From」の行。
  立証趣旨 … 書類の種類のひな形に、作成者・宛名・金額・日付を差し込む（例：「Aが Bから300万円を受領した事実」）。
            値が足りなければ短い決まった言い方（支払の事実）。
  備考   … 紙をスキャンしたPDFには「紙を電子化」（最高裁の記載例どおり。設定で切れる）。

1ページ目で作成日か作成者が分からなければ、最終ページ（署名欄のある下半分）も読む。
スキャナが付けた見えない文字層があるページは、自前のOCRでも読み、欄ごとに確かな方を採る。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ltl_prep.core.dates import find_dates, kanji_numerals, to_wareki_month, wareki_long
from ltl_prep.core.ocr_text import compact
from ltl_prep.core.page_lines import Line, has_scanner_layer, hidden_lines, is_scanned_page, page_lines
from ltl_prep.core.pdf_open import open_checked
from ltl_prep.core.schedule import PAPER_SCAN_REMARK

TITLE_ZONE = 0.40          # 標目を探す上部の割合
TITLE_MAX_CHARS = 30
TITLE_SIZE_RATIO = 1.3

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
}, key=lambda w: (-len(w), w)))   # 長い順。同じ長さは文字の順（毎回同じ順にする）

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
# 日付の役割。前にあれば作成日らしい語・作成日でない語
_DATE_GOOD = re.compile(r"(作成日|作成年月日|発行日|発行年月日|契約日|締結日|日付|送信日時|送信日|Date|証明日|診断日)\s*[:：]?\s*$",
                        re.IGNORECASE)
_DATE_BAD = re.compile(r"(期限|期日|有効|受付|振込予定|支払日|お支払日|納期|満了|開始|終了|期間|入社|退職|"
                       r"賃貸借期間|契約期間|入金予定|引渡日)\s*[:：]?\s*$")
_BIRTH = re.compile(r"(生年月日|生まれ)\s*([（(]?西暦[)）]?)?\s*[:：]?\s*$")
# 後ろにあれば作成日でない語：期間、生年月日（「…生」「…生まれ」「…(55歳)」。「生産」「生徒」「3歳児」などは除く）
_DATE_AFTER_BAD = re.compile(
    r"^\s*(まで|迄|〜|~|～|から|生まれ|生(?=\s*(?:$|[)）(（、,。・0-9満男女]))"
    r"|[(（]?\s*(?:当時|年齢)?\s*満?\s*[0-9]{1,3}\s*[歳才](?!児|以上|以下|未満))")

LAST_PAGE_ZONE = 0.5        # 最終ページは、この割合より下（署名欄）を読む（OCR のとき）
PURPOSE_MAX = 100

# 書類の種類 → 立証趣旨のひな形（{作成者} などを差し込む）。値が足りなければ TITLE_PURPOSE の短い文に戻す
PURPOSE_TEMPLATES = {
    "領収書": "{author}が{addressee}から{amount}を受領した事実",
    "請求書": "{author}が{addressee}に対し{amount}を請求した事実",
    "見積書": "{author}が{addressee}に対し{amount}の見積りを示した事実",
    "契約書": "{party1}と{party2}が{date}、{contract}を締結した事実",
    "合意書": "{party1}と{party2}が{date}、合意した事実",
    "通知書": "{author}が{addressee}に対し{date}付けで{title}を送付した事実",
    "メール": "{author}が{addressee}に対し{date}、本件メールを送信した事実",
}
# 本文の語 → 書類の種類の点数（標目が読めなくても種類が分かるように）
KIND_WORDS = {
    "領収書": (("正に領収", 2), ("領収いたしました", 2), ("但し", 1), ("領収", 1)),
    "請求書": (("ご請求申し上げます", 2), ("ご請求金額", 2), ("お振込先", 1), ("請求", 1)),
    "見積書": (("御見積", 2), ("お見積", 2), ("見積金額", 2)),
    "契約書": (("本契約", 1), ("締結する", 1), ("第1条", 1), ("契約", 1)),
    "合意書": (("合意する", 2), ("合意した", 2)),
    "通知書": (("通知します", 2), ("ご通知", 2), ("通知いたします", 2), ("催告", 2)),
    "メール": (("件名", 1), ("差出人", 1), ("From", 1), ("Subject", 1), ("送信日時", 1)),
    "診断書": (("傷病名", 2), ("病名", 1), ("診断", 1)),
    "陳述書": (("陳述します", 2), ("陳述人", 2)),
}
# 標目の表題語 → 種類
_TITLE_KIND = (("領収", "領収書"), ("請求書", "請求書"), ("見積", "見積書"), ("契約書", "契約書"),
               ("合意書", "合意書"), ("覚書", "合意書"), ("通知書", "通知書"), ("催告書", "通知書"),
               ("内容証明", "通知書"), ("診断書", "診断書"), ("陳述書", "陳述書"), ("登記", "登記"),
               ("全部事項証明書", "登記"), ("戸籍", "戸籍"), ("住民票", "戸籍"), ("判決", "裁判"),
               ("決定", "裁判"), ("調書", "裁判"))
_AMOUNT_LABEL = re.compile(r"(合計|総額|請求金額|ご請求金額|領収金額|御見積金額|見積金額|金額)")
_AMOUNT_RE = re.compile(r"(?:金|¥|￥)\s*([0-9][0-9,]{0,14})\s*(?:円|-|ー|也)?|([0-9][0-9,]{2,14})\s*円")
_PERSON_LABEL = re.compile(r"(陳述人|氏名|署名|申述人)\s*[:：]?\s*(.*)$")
_DOCTOR_RE = re.compile(r"(医師名|担当医|医師)\s*[:：]?\s*(.+)$")
_HOSPITAL_RE = re.compile(r"(病院|医院|クリニック|診療所)")
_LEGAL_BUREAU_RE = re.compile(r"([^\s　]{1,12}法務局(?:[^\s　]{1,8}(?:支局|出張所))?)")
_MAYOR_RE = re.compile(r"([^\s　]{1,10}(?:市|区|町|村)長)")
_COURT_RE = re.compile(r"([^\s　]{1,14}裁判所)")
_SEAL_TAIL = re.compile(r"\s*(印|㊞|㉤|\(印\)|（印）)$")
_ORG_ABBR = (("㈱", "株式会社"), ("㈲", "有限会社"), ("(株)", "株式会社"), ("(有)", "有限会社"))


@dataclass
class Draft:
    """1つのPDFの下書き。空の欄は「分からない」。sure に入っている欄は確か。"""
    title: str = ""
    date: str = ""         # 2024年3月15日 の形（書き出すときに和暦にする）
    author: str = ""
    purpose: str = ""
    remark: str = ""
    sure: set[str] = field(default_factory=set)
    by_ocr: bool = False
    kind: str = ""
    amount: str = ""       # 「300万円」の形（立証趣旨にだけ使う）
    addressee: str = ""
    scanned: bool | None = None   # 紙のスキャンか（None＝判定できない）
    notes: dict[str, str] = field(default_factory=dict)   # 欄ごとの説明（画面のツールチップ）

    def fields(self) -> dict[str, str]:
        return {"title": self.title, "date": self.date, "author": self.author, "purpose": self.purpose,
                "remark": self.remark}

    def note_scanned(self) -> None:
        """紙のスキャンなら備考に「紙を電子化」を入れる。どちらに判断したかを説明に残す。"""
        if self.scanned:
            self.remark = PAPER_SCAN_REMARK + ("、" + self.remark if self.remark else "")
            self.notes["remark"] = "紙をスキャンしたPDFと判断し、「紙を電子化」を入れました。"
        elif self.scanned is False:
            self.notes["remark"] = "もともとデータの書類と判断し、「紙を電子化」を入れていません。"


def _expand_org(text: str) -> str:
    for a, b in _ORG_ABBR:
        text = text.replace(a, b)
    return text


def _is_noise(t: str) -> bool:
    c = compact(t)
    return bool(_STAMP_RE.match(c) or _PAGENO_RE.match(c) or find_dates(t) or _ADDRESSEE_RE.search(t)
                or _MAIL_HEAD_RE.match(t))


# 挨拶・本文の文（「ご利用ありがとうございました」など）は、大きくても標目にしない
_SENTENCE_RE = re.compile(r"(ありがとう|ました|ます|です|ください|下さい|でした|ません)[。.!！]*$|。")


def _near_title_word(c: str) -> str:
    """1文字だけ読み違えた標目の言葉（「領収害」→「領収書」）。3文字以上の言葉で、長さが同じときだけ。"""
    for w in TITLE_WORDS:
        if len(w) >= 3 and len(c) == len(w) and sum(a != b for a, b in zip(c, w)) == 1:
            return w
    return ""


def guess_title(lines: list[Line]) -> tuple[str, bool]:
    """標目を選ぶ。上の方の大きい文字を重く見る（いちばん大きい行を優先。Opu 2026-12-10：タクシーの領収書で
    「ご利用ありがとうございました」を選んでいた）。標目の言葉を含む行は、そうでない行より優先する。"""
    lines = [ln for ln in lines if ln.page == 0]
    sizes = sorted(ln.size for ln in lines if ln.size > 0)
    body = sizes[len(sizes) // 2] if sizes else 0.0
    cands = []
    for ln in lines:
        if ln.y0 > TITLE_ZONE:
            continue
        c = compact(ln.text)
        if (not 2 <= len(c) <= TITLE_MAX_CHARS or _is_noise(ln.text) or _ORG_RE.search(c)
                or _SENTENCE_RE.search(c)):
            continue
        cands.append((ln, c))
    top = max((ln.size for ln, _c in cands), default=0.0)
    best, best_score, best_sure = "", 0.0, False
    for ln, c in cands:
        word = next((w for w in TITLE_WORDS if w in c), "")
        near = "" if word else _near_title_word(c)
        big = body > 0 and ln.size >= body * TITLE_SIZE_RATIO
        largest = body > 0 and ln.size > body * 1.1 and ln.size >= top * 0.95   # この中でいちばん大きい
        centered = abs((ln.x0 + ln.x1) / 2 - 0.5) < 0.15
        score = ((2.0 if word else 1.5 if near else 0.0) + (1.5 if big else 0.0) + (1.0 if largest else 0.0)
                 + (0.5 if centered else 0.0) - ln.y0)
        if (word or near or big or largest) and score > best_score:
            best = near if near and (big or largest) else c
            best_score, best_sure = score, bool(word and (big or centered))
    return best, best_sure


def _row_label(lines: list[Line], ln: Line) -> str:
    """表の形の書類で、日付のすぐ左にある見出し（「発行日」など）。「生年月日」だけは、間に性別などの欄が
    入ることがあるので、別の日付にぶつかるまで左へ探す。"""
    middle = (ln.y0 + ln.y1) / 2
    row = [o for o in lines if o.page == ln.page and o.x1 <= ln.x0 and o.y0 < middle < o.y1]
    for n, o in enumerate(sorted(row, key=lambda o: -o.x1)):
        if find_dates(o.text):
            break
        if _BIRTH.search(o.text) or (n == 0 and (_DATE_GOOD.search(o.text) or _DATE_BAD.search(o.text))):
            return o.text
    return ""


def guess_date(lines: list[Line], kind: str = "") -> tuple[str, bool, str]:
    """作成日を点数で選ぶ。戻り値: (2024年3月15日, 確かか, 備考に足す「R6.3頃作成」)。"""
    cands = []
    for i, ln in enumerate(lines):
        conv = kanji_numerals(ln.text)
        for f in find_dates(ln.text):
            before = conv[:f.start]
            if not before.replace("西暦", "").strip():   # 日付だけの行は、同じ段の左の見出しか、前の行をラベルとみなす
                before = _row_label(lines, ln)
                if not before and i > 0 and lines[i - 1].page == ln.page and abs(lines[i - 1].y1 - ln.y0) < 0.03:
                    before = lines[i - 1].text
            after = conv[f.end:]
            score = 0.0
            if _DATE_GOOD.search(before):
                score += 2.0
            if ln.y0 < 0.35 and ln.x0 > 0.45 and ln.page == 0:
                score += 1.0
            if ln.page == -1 and kind in ("契約書", "合意書", "陳述書"):
                score += 1.5
            if _DATE_BAD.search(before) or _BIRTH.search(before) or _DATE_AFTER_BAD.match(after):
                score -= 3.0
            cands.append((score, -len(cands), f))
    if not cands:
        return "", False, ""
    cands.sort(key=lambda c: (c[0], c[1]), reverse=True)
    best_score, _, f = cands[0]
    if best_score < -1.0:
        return "", False, ""
    others = [c for c in cands[1:] if (c[2].y, c[2].m, c[2].d) != (f.y, f.m, f.d)]
    distinct = {(c[2].y, c[2].m, c[2].d) for c in cands}
    sure = (best_score >= 2 and (not others or best_score - others[0][0] >= 1.5)) or \
        (len(distinct) == 1 and best_score >= 0)
    if f.d is None:
        return f"{f.y}年{f.m}月1日", False, f"{to_wareki_month(f.y, f.m)}頃作成"
    return f"{f.y}年{f.m}月{f.d}日", sure, ""


# --- 作成者・宛名・金額・種類 ---------------------------------------------------------

def _strip_name(text: str) -> str:
    t = re.sub(r"^(発行者|作成者|差出人|甲|乙|貸主|借主|売主|買主)\s*[:：]?\s*", "", text).strip()
    return _expand_org(_SEAL_TAIL.sub("", t)).strip()


def _person_name(text: str) -> str:
    """2〜10文字の名前らしい並び（印を除く）。そうでなければ空。"""
    t = compact(_SEAL_TAIL.sub("", text))
    if 2 <= len(t) <= 10 and not re.search(r"[0-9:：、。（）()]", t) and not _ORG_RE.search(t):
        return t
    return ""


def guess_author_by_kind(lines: list[Line], kind: str) -> tuple[str, bool]:
    if kind == "陳述書":
        for i, ln in enumerate(lines):
            if ln.y0 < 0.6 and ln.page == 0:
                continue
            m = _PERSON_LABEL.search(ln.text)
            if m:
                name = _person_name(m.group(2)) or (
                    _person_name(lines[i + 1].text) if i + 1 < len(lines) else "")
                if name:
                    return name, False
    if kind == "診断書":
        hosp = next((compact(ln.text) for ln in lines if _HOSPITAL_RE.search(ln.text)
                     and len(compact(ln.text)) <= 30 and not _ADDRESSEE_RE.search(ln.text)), "")
        doc = ""
        for ln in lines:
            m = _DOCTOR_RE.search(ln.text)
            if m:
                doc = _person_name(m.group(2))
                if doc:
                    break
        if hosp and doc:
            return f"{hosp}{doc}医師", False
        if hosp:
            return hosp, False
    if kind == "登記":
        for ln in reversed(lines):
            m = _LEGAL_BUREAU_RE.search(compact(ln.text))
            if m:
                return m.group(1), False
    if kind == "戸籍":
        for ln in reversed(lines):
            m = _MAYOR_RE.search(compact(ln.text))
            if m:
                return m.group(1), False
    if kind == "裁判":
        for ln in lines:
            m = _COURT_RE.search(compact(ln.text))
            if m:
                return m.group(1), False
    return "", False


def guess_author(lines: list[Line], kind: str = "") -> tuple[str, bool]:
    for ln in lines:
        m = _MAIL_FROM_RE.match(ln.text)
        if m:
            name = re.sub(r"\s*<[^<>]*>?\s*$", "", m.group(2)).strip()
            return _expand_org(name)[:60], bool(name)
    if kind:
        name, sure = guess_author_by_kind(lines, kind)
        if name:
            return name, sure
    parties = []   # 契約書の末尾の「甲 ○○株式会社」「乙 ××」は両者を作成者にする
    for ln in lines:
        m = _PARTY_RE.match(ln.text)
        if m and _ORG_RE.search(compact(m.group(2))) and (ln.y0 > 0.3 or ln.page == -1):
            parties.append(_strip_name(m.group(2)))
    if len(parties) >= 2:
        return "・".join(dict.fromkeys(parties)), False
    date_lines = [ln for ln in lines if find_dates(ln.text)]
    cands = []
    for i, ln in enumerate(lines):
        c = compact(ln.text)
        if not _ORG_RE.search(c) or _ADDRESSEE_RE.search(ln.text) or len(c) > 40:
            continue
        if i + 1 < len(lines) and _ADDRESSEE_RE.fullmatch(compact(lines[i + 1].text) or "x"):
            continue   # 次の行が「御中」だけ（宛名）
        if re.match(r"^(場所|住所|所在地|振込先|お振込先|口座|宛先|To|TO|Cc|CC|件名)", ln.text):
            continue
        score = 0.0
        if ln.x0 > 0.45:
            score += 1.0                                  # 右寄り（差出人の定位置）
        if any(abs(ln.y0 - d.y0) < 0.08 and d.page == ln.page for d in date_lines):
            score += 1.0                                  # 日付の近く
        if ln.y0 > 0.6 or ln.page == -1:
            score += 0.5                                  # 下部の署名欄
        if ln.y0 < 0.12 and ln.x0 < 0.3:
            score -= 1.0                                  # 左上は宛名のことが多い
        cands.append((score, _strip_name(ln.text)))
    if not cands:
        return "", False
    cands.sort(key=lambda x: -x[0])
    sure = cands[0][0] >= 1.5 and (len(cands) == 1 or cands[0][0] - cands[1][0] >= 1.0)
    return cands[0][1], sure


def guess_addressee(lines: list[Line]) -> str:
    """上部の「○○ 御中」「○○ 様」の行から宛名（敬称を除く）。"""
    for ln in lines:
        if ln.page != 0 or ln.y0 > 0.35:
            continue
        m = re.match(r"^(.+?)\s*(御中|様|殿)\s*$", ln.text)
        if m:
            name = _expand_org(m.group(1)).strip()
            name = re.sub(r"^(宛先|宛名)\s*[:：]\s*", "", name)
            if 2 <= len(compact(name)) <= 40:
                return compact(name) if not re.search(r"[A-Za-z]", name) else name
    for ln in lines:
        m = re.match(r"^(宛先|To)\s*[:：]\s*(.+)$", ln.text, re.IGNORECASE)
        if m:
            return _expand_org(re.sub(r"\s*<[^<>]*>?\s*$", "", m.group(2)).strip())
    return ""


def _format_amount(n: int) -> str:
    if n >= 10000 and n % 10000 == 0:
        return f"{n // 10000:,}万円"
    return f"{n:,}円"


def guess_amount(lines: list[Line]) -> str:
    labeled, plain = [], []
    for ln in lines:
        for m in _AMOUNT_RE.finditer(ln.text):
            raw = (m.group(1) or m.group(2) or "").replace(",", "")
            if not raw.isdigit() or len(raw) > 12:
                continue
            n = int(raw)
            if n <= 0:
                continue
            (labeled if _AMOUNT_LABEL.search(ln.text) or ln.text.lstrip().startswith(("金", "¥", "￥"))
             else plain).append(n)
    pool = labeled or plain
    return _format_amount(max(pool)) if pool else ""


def guess_kind(lines: list[Line], title: str) -> str:
    for word, kind in _TITLE_KIND:
        if word in title:
            return kind
    text = "\n".join(ln.text for ln in lines)
    scores = {k: sum(pt for w, pt in words if w in text) for k, words in KIND_WORDS.items()}
    kind, best = max(scores.items(), key=lambda kv: kv[1]) if scores else ("", 0)
    return kind if best >= 2 else ""


def build_purpose(kind: str, title: str, author: str, addressee: str, amount: str, date: str) -> tuple[str, bool]:
    """立証趣旨。ひな形に値を差し込めればその文（確かではない）、足りなければ短い決まった言い方。"""
    tmpl = PURPOSE_TEMPLATES.get(kind)
    vals = {"author": author, "addressee": addressee, "amount": amount, "title": title,
            "date": wareki_long(date)}
    if kind in ("契約書", "合意書"):
        parts = author.split("・") if author else []
        if len(parts) == 2:
            vals["party1"], vals["party2"] = parts
        vals["contract"] = re.sub(r"書$", "", title) if title else ""
    if tmpl:
        keys = re.findall(r"{(\w+)}", tmpl)
        if all(vals.get(k) for k in keys):
            text = tmpl.format(**vals)
            if len(text) <= PURPOSE_MAX:
                return text, False
    return guess_purpose(title), True


def guess_purpose(title: str) -> str:
    for word, purpose in TITLE_PURPOSE:
        if word in title:
            return purpose
    return ""


def draft_from_lines(lines: list[Line]) -> Draft:
    d = Draft()
    d.title, t_sure = guess_title(lines)
    d.kind = guess_kind(lines, d.title)
    d.date, dt_sure, month_note = guess_date(lines, d.kind)
    if month_note:
        d.remark = month_note
    d.author, a_sure = guess_author(lines, d.kind)
    d.addressee = guess_addressee(lines)
    d.amount = guess_amount(lines)
    d.purpose, p_short = build_purpose(d.kind, d.title, d.author, d.addressee, d.amount, d.date)
    for key, ok in (("title", t_sure), ("date", dt_sure), ("author", a_sure)):
        if ok and getattr(d, key):
            d.sure.add(key)
    if d.purpose and p_short and "title" in d.sure:
        d.sure.add("purpose")
    return d


def _merge(text_d: Draft, ocr_d: Draft, ocr_lines_: list[Line]) -> Draft:
    """スキャナの文字層の下書きと自前のOCRの下書きを、欄ごとに合わせる（どちらも黄色）。"""
    avg = [ln.conf for ln in ocr_lines_ if ln.conf is not None]
    conf = sum(avg) / len(avg) if avg else 0.0
    out = Draft(by_ocr=True)
    for key in ("title", "date", "author", "remark", "kind", "addressee", "amount"):
        a, b = getattr(text_d, key), getattr(ocr_d, key)
        if a and b and a != b:
            setattr(out, key, b if conf >= 0.85 else a)
        else:
            setattr(out, key, b or a)
    out.purpose, _ = build_purpose(out.kind, out.title, out.author, out.addressee, out.amount, out.date)
    return out


def draft_pdf(path: str, use_ocr: bool | None = None, paper_remark: bool = True) -> Draft:
    """1つのPDFの下書きを作る。元のPDFは変更しない。読めないPDFは ValueError。

    paper_remark: 紙のスキャンと判定したPDFの備考に「紙を電子化」を入れる。
    """
    if use_ocr is None:
        from ltl_prep.core import ocr
        use_ocr = ocr.available()
    with open_checked(path, "読み取れません") as doc:
        page = doc[0]
        scanned = is_scanned_page(page)
        scanner_layer = has_scanner_layer(page)
        lines, by_ocr = page_lines(page, use_ocr)
        d = draft_from_lines(lines)
        if scanner_layer and by_ocr:
            # スキャナが付けた見えない文字層も読み、欄ごとに合わせる
            hidden = hidden_lines(page)
            if hidden:
                d = _merge(draft_from_lines(hidden), d, lines)
        # 1ページ目で作成日か作成者が分からなければ、最終ページ（下半分）も読む
        if doc.page_count >= 2 and (not d.date or not d.author
                                    or "date" not in d.sure or "author" not in d.sure):
            last = doc[doc.page_count - 1]
            more, more_ocr = page_lines(last, use_ocr, -1, (LAST_PAGE_ZONE, 1.0))
            if more:
                d2 = draft_from_lines(lines + more)
                for key in ("date", "author"):
                    if not getattr(d, key) or (key not in d.sure and getattr(d2, key)):
                        setattr(d, key, getattr(d2, key))
                        d.sure.discard(key)
                        if key in d2.sure:
                            d.sure.add(key)
                if d2.remark and not d.remark:
                    d.remark = d2.remark
                d.purpose, _ = build_purpose(d.kind, d.title, d.author, d.addressee, d.amount, d.date)
                by_ocr = by_ocr or more_ocr
    d.by_ocr = by_ocr
    d.scanned = scanned
    if paper_remark:
        d.note_scanned()
    if by_ocr:
        d.sure.clear()   # OCR で読んだ欄は、確かそうでも人に確かめてもらう
    return d


@dataclass
class DraftResult:
    path: str
    draft: Draft | None
    error: str = ""


def draft_many(paths: list[str], progress=None, should_stop=lambda: False,
               paper_remark: bool = True) -> list[DraftResult]:
    """複数のPDFの下書き。1件の失敗では止めない。"""
    out = []
    total = len(paths)
    for i, p in enumerate(paths):
        if should_stop():
            break
        if progress is not None:
            progress(i, total)
        try:
            out.append(DraftResult(p, draft_pdf(p, paper_remark=paper_remark)))
        except ValueError as exc:
            out.append(DraftResult(p, None, str(exc)))
        except Exception:  # noqa: BLE001 — 想定外の失敗は中身を出さない
            out.append(DraftResult(p, None, "読み取れませんでした"))
    if progress is not None:
        progress(total, total)
    return out
