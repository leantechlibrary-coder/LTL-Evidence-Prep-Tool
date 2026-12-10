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

import datetime as _dt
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
# 元号の始まりと終わり（この範囲の外の日付は読み違いとして採らない）
_ERA_RANGE = {"令和": (_dt.date(2019, 5, 1), None), "平成": (_dt.date(1989, 1, 8), _dt.date(2019, 4, 30)),
              "昭和": (_dt.date(1926, 12, 25), _dt.date(1989, 1, 7))}
_ERA_NAME = {"R": "令和", "H": "平成", "S": "昭和", "令和": "令和", "平成": "平成", "昭和": "昭和"}
# 日付の役割。前にあれば作成日らしい語・作成日でない語
_DATE_GOOD = re.compile(r"(作成日|作成年月日|発行日|発行年月日|契約日|締結日|日付|送信日時|送信日|Date|証明日|診断日)\s*[:：]?\s*$",
                        re.IGNORECASE)
_DATE_BAD = re.compile(r"(期限|期日|有効|生年月日|生まれ|受付|振込予定|支払日|お支払日|納期|満了|開始|終了|期間|入社|退職|"
                       r"賃貸借期間|契約期間|入金予定|引渡日)\s*[:：]?\s*$")
_DATE_AFTER_BAD = re.compile(r"^\s*(まで|迄|〜|~|～|から)")
_ERA_BASE = {"令和": 2018, "R": 2018, "平成": 1988, "H": 1988, "昭和": 1925, "S": 1925}
_SPACE_NEAR_CJK = re.compile(r"(?<=[^\x00-\x7F])\s+|\s+(?=[^\x00-\x7F])")
# OCR は数字の間に空白を入れることがある（「1 2月」「2 0 2 4 / 3 / 2 2」）。時刻（10:15）の前は詰めない
_SPACE_IN_NUMBER = re.compile(r"(?<=[0-9/.\-])\s+(?=[0-9/.\-年月日])(?![0-9]{1,2}[:：])")
# OCR が出しがちな異体字・記号を、よく使う字にそろえる
_OCR_VARIANTS = str.maketrans({"產": "産", "樣": "様", "錄": "録"})   # 人名に使う異体字（髙・﨑など）はそろえない
_DASH_IN_CJK = re.compile(r"(?<=[\u4e00-\u9fff])[—―‐-](?=[\u4e00-\u9fff])")
OCR_JOIN_GAP = 1.5         # 同じ高さで、この文字数分（箱の高さ×）より近い OCR の箱はつなげる


PAPER_SCAN_REMARK = "紙を電子化"
SCAN_IMAGE_COVER = 0.85     # 画像がページのこの割合以上を覆えば、紙のスキャンとみなす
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


@dataclass(frozen=True)
class Line:
    text: str          # NFKC にそろえ、日本語の間の空白を除いたもの
    x0: float          # ページの幅・高さに対する割合（0〜1）
    y0: float
    x1: float
    y1: float
    size: float        # 文字の大きさ（ポイント。OCR は箱の高さからの見積もり）
    page: int = 0      # 0＝1ページ目、-1＝最終ページ
    conf: float | None = None   # OCR の確信度（テキスト層は None）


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


def _clean(text: str) -> str:
    t = unicodedata.normalize("NFKC", text)
    t = _SPACE_NEAR_CJK.sub("", t)
    return re.sub(r"\s+", " ", t).strip()


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


# --- 文字を取り出す --------------------------------------------------------------

def text_lines(page, page_tag: int = 0) -> list[Line]:
    """テキスト層の見える行（見た目の向き・位置で）。見えない文字（スキャナのOCR層）は除く。"""
    rect = page.rect
    w, h = rect.width or 1.0, rect.height or 1.0
    mat = page.rotation_matrix
    out = []
    flags = pymupdf.TEXT_PRESERVE_WHITESPACE
    for block in page.get_text("dict", flags=flags).get("blocks", ()):
        for line in block.get("lines", ()):
            spans = line.get("spans", ())
            t = _clean("".join(sp.get("text", "") for sp in spans))
            if not t:
                continue
            r = pymupdf.Rect(line["bbox"]) * mat
            size = max((sp.get("size", 0.0) for sp in spans), default=0.0)
            out.append(Line(t, r.x0 / w, r.y0 / h, r.x1 / w, r.y1 / h, float(size), page_tag))
    out.sort(key=lambda ln: (round(ln.y0 * 200), ln.x0))
    return out[:MAX_LINES]


def page_profile(page) -> tuple[int, int, float]:
    """(見える文字の数, 見えない文字の数, 画像が覆う割合)。"""
    visible = invisible = 0
    try:
        for span in page.get_texttrace():
            n = sum(1 for ch in span.get("chars", ()) if ch[0] > 32)
            if span.get("type") == 3 or not span.get("opacity", 1):
                invisible += n
            else:
                visible += n
    except Exception:  # noqa: BLE001 — 読めない中身は文字なし扱い
        pass
    area = page.rect.width * page.rect.height or 1.0
    cover = 0.0
    try:
        for info in page.get_image_info():
            r = pymupdf.Rect(info["bbox"]) & page.rect
            cover = max(cover, (r.width * r.height) / area if not r.is_empty else 0.0)
    except Exception:  # noqa: BLE001
        pass
    return visible, invisible, cover


def is_scanned_page(page) -> bool:
    """紙をスキャンしたページか。画像がほぼ全面を覆い、見える文字がほとんどない。"""
    visible, _invisible, cover = page_profile(page)
    return cover >= SCAN_IMAGE_COVER and visible < MIN_TEXT_CHARS


def _has_scanner_layer(page) -> bool:
    """スキャナが付けた見えない文字層があるか。"""
    visible, invisible, cover = page_profile(page)
    return cover >= SCAN_IMAGE_COVER and visible < MIN_TEXT_CHARS and invisible >= MIN_TEXT_CHARS


def hidden_text_lines(page, page_tag: int = 0) -> list[Line]:
    """見えない文字層も含めた行（スキャナのOCR層を補助に使うとき）。"""
    return text_lines(page, page_tag)


def _expand_org(text: str) -> str:
    for a, b in _ORG_ABBR:
        text = text.replace(a, b)
    return text


def _ocr_text(text: str) -> str:
    t = _clean(text).translate(_OCR_VARIANTS)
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
        n = len(word)
        for m in re.finditer(r"(?=(.{%d}))" % n, t):
            seg = m.group(1)
            if seg != word and sum(a != b for a, b in zip(seg, word)) == 1 and seg[-2:] != word[-2:] \
                    or (seg != word and sum(a != b for a, b in zip(seg, word)) == 1 and seg[:2] == word[:2]):
                t = t.replace(seg, word, 1)
    return t


def _join_boxes(boxes: list[tuple]):
    """OCR が1行を2つの箱に分けたもの（「医療法人社団青葉会」「青葉クリニック」）をつなげる。

    boxes: (文字, x0, y0, x1, y1[, 確信度])。確信度は低い方を残す。
    """
    boxes = sorted(boxes, key=lambda b: b[1])   # 左から順に、右へつなげる
    out: list[list] = []
    for b in boxes:
        t, x0, y0, x1, y1 = b[:5]
        conf = b[5] if len(b) > 5 else 1.0
        hgt = y1 - y0
        for o in out:
            oh = o[4] - o[2]
            same_row = abs((o[2] + o[4]) / 2 - (y0 + y1) / 2) < min(hgt, oh) * 0.4
            if same_row and -min(hgt, oh) <= x0 - o[3] < max(hgt, oh) * OCR_JOIN_GAP:
                o[0] += " " + t
                o[3], o[2], o[4] = x1, min(o[2], y0), max(o[4], y1)
                o[5] = min(o[5], conf)
                break
        else:
            out.append([t, x0, y0, x1, y1, conf])
    return out


def ocr_lines(page, page_tag: int = 0, y_range: tuple[float, float] = (0.0, 1.0)) -> list[Line]:
    from ltl_prep.core import ocr
    rect = page.rect
    w, h = rect.width or 1.0, rect.height or 1.0
    boxes = [(ln.text, *ln.rect, ln.confidence) for ln in ocr.read_page(page, y_range=y_range)
             if not ln.vertical]   # 縦書きは読み違いが多いので使わない
    out = [Line(_ocr_text(t), x0 / w, y0 / h, x1 / w, y1 / h, (y1 - y0) * 0.8, page_tag, conf)
           for t, x0, y0, x1, y1, conf in _join_boxes(boxes)]
    out.sort(key=lambda ln: (round(ln.y0 * 200), ln.x0))
    return out[:MAX_LINES]


def _open(path: str):
    doc = pymupdf.open(path)
    if doc.needs_pass or doc.is_encrypted:
        doc.close()
        raise ValueError("パスワードで保護されたPDFのため読み取れません。")
    if doc.page_count == 0:
        doc.close()
        raise ValueError("ページがないPDFです。")
    return doc


def _page_lines(page, use_ocr: bool, page_tag: int, y_range=(0.0, 1.0)) -> tuple[list[Line], bool]:
    lines = text_lines(page, page_tag)
    if sum(len(_compact(ln.text)) for ln in lines) >= MIN_TEXT_CHARS and not _has_scanner_layer(page):
        return lines, False
    if not use_ocr:
        return lines, False
    return ocr_lines(page, page_tag, y_range), True


def first_page_lines(path: str, use_ocr: bool) -> tuple[list[Line], bool]:
    """1ページ目の行と、OCR で読んだかどうか。読めないPDFは ValueError。"""
    with _open(path) as doc:
        return _page_lines(doc[0], use_ocr, 0)


def page_text(path: str, max_chars: int = 2000) -> str:
    """1ページ目の文字（テキスト層。なければPC内のOCR）。AIに添えるため。通信しない。"""
    from ltl_prep.core import ocr
    with _open(path) as doc:
        lines, _ = _page_lines(doc[0], ocr.available(), 0)
    return "\n".join(ln.text for ln in lines)[:max_chars]


# --- 日付 ------------------------------------------------------------------------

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


def _valid(y: int, m: int, d: int | None, era: str | None, today: _dt.date) -> bool:
    try:
        day = _dt.date(y, m, d or 1)
    except ValueError:
        return False
    if day > today:
        return False
    if era:
        lo, hi = _ERA_RANGE[_ERA_NAME[era]]
        last = _dt.date(y, m, 28) if d is None else day
        if day < lo and last < lo or (hi and day > hi):
            return False
    return True


def find_dates(text: str, today: _dt.date | None = None) -> list[FoundDate]:
    today = today or _dt.date.today()
    t = kanji_numerals(text)
    out: list[FoundDate] = []
    taken: list[tuple[int, int]] = []
    for rx, wareki in ((_WAREKI_RE, True), (_SEIREKI_RE, False)):
        for m in rx.finditer(t):
            if wareki:
                yy = 1 if m.group(2) == "元" else int(m.group(2))
                y, era = _ERA_BASE[m.group(1)] + yy, m.group(1)
                mo, d = int(m.group(3)), int(m.group(4))
            else:
                y, era = int(m.group(1)), None
                mo, d = int(m.group(2)), int(m.group(3))
            if _valid(y, mo, d, era, today):
                out.append(FoundDate(y, mo, d, m.start(), m.end()))
                taken.append((m.start(), m.end()))
    for rx, wareki in ((_WAREKI_MONTH_RE, True), (_SEIREKI_MONTH_RE, False)):
        for m in rx.finditer(t):
            if any(a <= m.start() < b for a, b in taken):
                continue
            if wareki:
                yy = 1 if m.group(2) == "元" else int(m.group(2))
                y, era = _ERA_BASE[m.group(1)] + yy, m.group(1)
                mo = int(m.group(3))
            else:
                y, era = int(m.group(1)), None
                mo = int(m.group(2))
            if _valid(y, mo, None, era, today):
                out.append(FoundDate(y, mo, None, m.start(), m.end()))
    return sorted(out, key=lambda f: f.start)


def _dates_in(text: str) -> list[tuple[int, int, int]]:
    return [(f.y, f.m, f.d) for f in find_dates(text) if f.d is not None]


def to_wareki_month(y: int, m: int) -> str:
    """2024, 3 → R6.3（備考の「頃作成」用）。"""
    for start, abbr, base in ((_dt.date(2019, 5, 1), "R", 2019), (_dt.date(1989, 1, 8), "H", 1989),
                              (_dt.date(1926, 12, 25), "S", 1926)):
        if _dt.date(y, m, 28) >= start:
            return f"{abbr}{y - base + 1}.{m}"
    return f"{y}.{m}"


def _is_noise(t: str) -> bool:
    c = _compact(t)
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
        c = _compact(ln.text)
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


def guess_date(lines: list[Line], kind: str = "") -> tuple[str, bool, str]:
    """作成日を点数で選ぶ。戻り値: (2024年3月15日, 確かか, 備考に足す「R6.3頃作成」)。"""
    cands = []
    for i, ln in enumerate(lines):
        conv = kanji_numerals(ln.text)
        for f in find_dates(ln.text):
            before = conv[:f.start]
            if not before.strip() and i > 0 and lines[i - 1].page == ln.page \
                    and abs(lines[i - 1].y1 - ln.y0) < 0.03:
                before = lines[i - 1].text   # 日付だけの行は、前の行をラベルとみなす
            after = conv[f.end:]
            score = 0.0
            if _DATE_GOOD.search(before):
                score += 2.0
            if ln.y0 < 0.35 and ln.x0 > 0.45 and ln.page == 0:
                score += 1.0
            if ln.page == -1 and kind in ("契約書", "合意書", "陳述書"):
                score += 1.5
            if _DATE_BAD.search(before) or _DATE_AFTER_BAD.match(after):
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
    t = _compact(_SEAL_TAIL.sub("", text))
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
        hosp = next((_compact(ln.text) for ln in lines if _HOSPITAL_RE.search(ln.text)
                     and len(_compact(ln.text)) <= 30 and not _ADDRESSEE_RE.search(ln.text)), "")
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
            m = _LEGAL_BUREAU_RE.search(_compact(ln.text))
            if m:
                return m.group(1), False
    if kind == "戸籍":
        for ln in reversed(lines):
            m = _MAYOR_RE.search(_compact(ln.text))
            if m:
                return m.group(1), False
    if kind == "裁判":
        for ln in lines:
            m = _COURT_RE.search(_compact(ln.text))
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
        if m and _ORG_RE.search(_compact(m.group(2))) and (ln.y0 > 0.3 or ln.page == -1):
            parties.append(_strip_name(m.group(2)))
    if len(parties) >= 2:
        return "・".join(dict.fromkeys(parties)), False
    date_lines = [ln for ln in lines if find_dates(ln.text)]
    cands = []
    for i, ln in enumerate(lines):
        c = _compact(ln.text)
        if not _ORG_RE.search(c) or _ADDRESSEE_RE.search(ln.text) or len(c) > 40:
            continue
        if i + 1 < len(lines) and _ADDRESSEE_RE.fullmatch(_compact(lines[i + 1].text) or "x"):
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
            if 2 <= len(_compact(name)) <= 40:
                return _compact(name) if not re.search(r"[A-Za-z]", name) else name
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
            "date": _wareki_long(date)}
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


def _wareki_long(date: str) -> str:
    m = re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})日", date or "")
    if not m:
        return ""
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    day = _dt.date(y, mo, d)
    for start, name, base in ((_dt.date(2019, 5, 1), "令和", 2019), (_dt.date(1989, 1, 8), "平成", 1989),
                              (_dt.date(1926, 12, 25), "昭和", 1926)):
        if day >= start:
            n = y - base + 1
            return f"{name}{'元' if n == 1 else n}年{mo}月{d}日"
    return date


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
    with _open(str(Path(path))) as doc:
        page = doc[0]
        scanned = is_scanned_page(page)
        scanner_layer = _has_scanner_layer(page)
        lines, by_ocr = _page_lines(page, use_ocr, 0)
        d = draft_from_lines(lines)
        if scanner_layer and by_ocr:
            # スキャナが付けた見えない文字層も読み、欄ごとに合わせる
            hidden = _hidden_lines(page)
            if hidden:
                d = _merge(draft_from_lines(hidden), d, lines)
        # 1ページ目で作成日か作成者が分からなければ、最終ページ（下半分）も読む
        if doc.page_count >= 2 and (not d.date or not d.author
                                    or "date" not in d.sure or "author" not in d.sure):
            last = doc[doc.page_count - 1]
            more, more_ocr = _page_lines(last, use_ocr, -1, (LAST_PAGE_ZONE, 1.0))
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
        if scanned:
            d.remark = PAPER_SCAN_REMARK + ("、" + d.remark if d.remark else "")
            d.notes["remark"] = "紙をスキャンしたPDFと判断し、「紙を電子化」を入れました。"
        else:
            d.notes["remark"] = "もともとデータの書類と判断し、「紙を電子化」を入れていません。"
    if by_ocr:
        d.sure.clear()   # OCR で読んだ欄は、確かそうでも人に確かめてもらう
    return d


def _hidden_lines(page) -> list[Line]:
    """見えない文字層の行。"""
    rect = page.rect
    w, h = rect.width or 1.0, rect.height or 1.0
    mat = page.rotation_matrix
    out = []
    for block in page.get_text("dict").get("blocks", ()):
        for line in block.get("lines", ()):
            t = _clean("".join(sp.get("text", "") for sp in line.get("spans", ())))
            if not t:
                continue
            r = pymupdf.Rect(line["bbox"]) * mat
            size = max((sp.get("size", 0.0) for sp in line.get("spans", ())), default=0.0)
            out.append(Line(t, r.x0 / w, r.y0 / h, r.x1 / w, r.y1 / h, float(size)))
    out.sort(key=lambda ln: (round(ln.y0 * 200), ln.x0))
    return out[:MAX_LINES]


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
