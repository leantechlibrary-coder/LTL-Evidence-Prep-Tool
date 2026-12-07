"""PDF分割の区切り候補を、AIを使わずにPDFの中身から推定する（ローカル推定）。

候補はあくまで提案で、区切りを決めるのは人（画面で押して確定する）。ここでは区切りを付けない。

手がかり（どれも PC の中だけで調べる。通信はしない）:
  テキスト層があるページ
    - ページ番号が 1 に戻る（「1/3」「- 1 -」「1頁」など、ページの上下の端の短い行）。続きの番号なら区切らない
    - 前のページが「3/3」のように最後のページ
    - ページ上部に、表題らしい行（「契約書」「請求書」など、または周りより大きな文字の短い行）
    - ページ上部の右側に号証の印（「甲第1号証」「乙2」など）
    - メールの見出し（「件名：」「Subject:」など）がページ上部にある
    - ページ上部に日付（「令和6年4月1日」「2024年4月1日」など）
    - 前のページの最後が「以上」で終わっている
  テキスト層がないページ（画像だけのスキャン）
    - 前のページが白紙
    - 用紙の大きさ・向きが前のページと変わる
  テキスト層のないページ（白紙を除く）は、OCR のモデルがあれば上部（3割）だけ OCR で読み、
  テキスト層と同じ手がかりを探す（ページの下端は読まないので、下端のページ番号・「以上」は使えない）。
  OCR で自信のない行（縦書き・かすれ等）は手がかりに使わず、そのページの候補は「高」にしない。

確信度は手がかりの重みの合計から「高・中・低」に分ける。重みは経験的な値で、
実際の束で当たり具合を見て調整する（docs/notes.md に記録する）。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

TOP_RATIO = 0.30           # 「ページ上部」とみなす高さの割合（分割の判定は上の3割を見る）
EDGE_RATIO = 0.12          # ページ番号を探す上下の端の割合
MIN_TEXT_CHARS = 8         # これ未満の文字数のページは「テキスト層なし」とみなす
TITLE_MAX_CHARS = 24       # 表題とみなす行の長さの上限（空白を除く）
TITLE_SIZE_RATIO = 1.35    # 本文の文字の大きさの何倍以上なら「大きな文字」
BLANK_DARK_RATIO = 0.003   # 暗い画素がこの割合未満なら白紙
BLANK_SAMPLE_WIDTH = 80    # 白紙の判定に描く幅（画素）
SIZE_TOLERANCE = 0.06      # 用紙の大きさが「変わった」とみなす差（割合）
MAX_PAGES = 5000           # これより多いページは調べない（固まって見えるのを避ける）

# 確信度の境目（重みの合計）
LEVEL_HIGH = 0.70
LEVEL_MID = 0.40
LEVEL_LOW = 0.20

HIGH, MID, LOW = "高", "中", "低"

# 証拠によく出る表題。ページ上部の短い行にあれば手がかりにする
TITLE_WORDS = (
    "契約書", "覚書", "合意書", "念書", "確認書", "誓約書", "承諾書", "同意書", "協定書",
    "請求書", "領収書", "領収証", "見積書", "納品書", "注文書", "発注書", "受注書", "注文請書",
    "請書", "明細書", "計算書", "精算書", "申込書", "申請書", "届出書", "依頼書",
    "通知書", "催告書", "通告書", "回答書", "照会書", "内容証明", "警告書", "解除通知",
    "陳述書", "報告書", "意見書", "鑑定書", "診断書", "証明書", "登記事項証明書",
    "全部事項証明書", "履歴事項", "戸籍", "住民票", "印鑑登録証明書", "議事録", "決議書",
    "委任状", "定款", "規程", "規則", "就業規則", "給与明細", "源泉徴収票", "賃金台帳",
    "タイムカード", "出勤簿", "写真撮影報告書", "現場写真", "図面", "帳簿", "通帳",
    "取引履歴", "預金", "残高証明書", "判決", "決定", "調書", "審判", "和解", "訴状",
    "答弁書", "準備書面", "公正証書", "名刺", "パンフレット", "案内", "お知らせ", "ご案内",
    "企画書", "提案書", "仕様書", "保険証券", "検査済証", "確認済証", "許可証",
)

# 号証の印（甲第1号証・乙A第2号証の3・甲1 など）。
_STAMP_RE = re.compile(r"^[甲乙丙丁][A-ZＡ-Ｚ]?(第)?[0-9０-９]{1,4}(号証)?([のー\-－][0-9０-９]{1,3})?$")
_MAIL_RE = re.compile(r"^(件名|差出人|宛先|送信者|送信日時|Subject|From|To|Date)\s*[:：]", re.IGNORECASE)
_DATE_RE = re.compile(
    r"(令和|平成|昭和|R|H|S)\s*[0-9０-９元]{1,2}\s*[年.．/]\s*[0-9０-９]{1,2}\s*[月.．/]\s*[0-9０-９]{1,2}"
    r"|[12][0-9]{3}\s*[年./\-]\s*[0-9]{1,2}\s*[月./\-]\s*[0-9]{1,2}")
# ページ番号。名前付きの組 n（このページの番号）と t（全ページ数。ないこともある）
_PAGENO_RES = (
    re.compile(r"^(?:p\.?|ページ|頁)?\s*(?P<n>[0-9]{1,3})\s*/\s*(?P<t>[0-9]{1,3})\s*(?:ページ|頁)?$", re.IGNORECASE),
    re.compile(r"^(?P<n>[0-9]{1,3})\s*of\s*(?P<t>[0-9]{1,3})$", re.IGNORECASE),
    re.compile(r"^全?\s*(?P<t>[0-9]{1,3})\s*(?:ページ|頁|枚)\s*中\s*(?:の\s*)?第?\s*(?P<n>[0-9]{1,3})\s*(?:ページ|頁|枚)?(?:目)?$"),
    re.compile(r"^(?:第\s*)?(?P<n>[0-9]{1,3})\s*(?:ページ|頁)$"),
    re.compile(r"^[-－―‐ー]\s*(?P<n>[0-9]{1,3})\s*[-－―‐ー]$"),
    re.compile(r"^[(（]\s*(?P<n>[0-9]{1,3})\s*[)）]$"),
    re.compile(r"^(?:p\.?|page)\s*(?P<n>[0-9]{1,3})$", re.IGNORECASE),
)


@dataclass(frozen=True)
class SplitCandidate:
    page: int                  # 新しいファイルの先頭にするページ（0始まり）
    score: float               # 手がかりの重みの合計（0〜1）
    level: str                 # 高・中・低
    reasons: tuple[str, ...]   # 画面に出す理由


@dataclass
class SplitEstimate:
    page_count: int
    candidates: list[SplitCandidate]
    image_only_pages: list[int] = field(default_factory=list)   # テキスト層のないページ（0始まり）
    truncated: bool = False    # ページが多すぎて途中までしか調べていない
    ocr_pages: list[int] = field(default_factory=list)   # OCR で上部を読んだページ
    ocr_used: bool = False     # OCR を使える状態だったか

    def by_page(self) -> dict[int, SplitCandidate]:
        return {c.page: c for c in self.candidates}


@dataclass
class PageFeatures:
    """1ページ分の手がかり。テストでは直接作って score_pages に渡せる。"""
    width: float = 595.0
    height: float = 842.0
    has_text: bool = False
    blank: bool = False
    page_number: tuple[int, int | None] | None = None   # (番号, 全ページ数)
    title: str = ""            # 表題らしい行（なければ空）
    title_by_size: bool = False   # 表題語ではなく文字の大きさで判断した
    stamp: bool = False
    mail_header: bool = False
    date_at_top: bool = False
    ends_with_ijo: bool = False
    ocr: bool = False          # テキスト層がなく OCR で読んだ（上部だけ）
    ocr_uncertain: bool = False   # OCR で自信のない行（縦書き・かすれ等）があった


def _norm(s: str) -> str:
    """全角英数を半角に、空白を詰める。"""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s)).strip()


def _compact(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def parse_page_number(line: str) -> tuple[int, int | None] | None:
    """「1/3」「- 2 -」「3頁」などを (番号, 全ページ数) にする。当たらなければ None。"""
    s = _norm(line)
    if not s or len(s) > 16:
        return None
    for rx in _PAGENO_RES:
        m = rx.match(s)
        if m:
            n = int(m.group("n"))
            total = int(m.group("t")) if "t" in rx.groupindex else None
            if n < 1 or (total is not None and (total < 1 or n > total)):
                return None
            return n, total
    return None


def is_stamp_text(line: str) -> bool:
    return bool(_STAMP_RE.match(_compact(line)))


def find_title_word(line: str) -> str:
    """行が表題らしければ当たった表題語を返す。長い行（本文）は表題とみなさない。"""
    s = _compact(line)
    if not s or len(s) > TITLE_MAX_CHARS:
        return ""
    for w in TITLE_WORDS:
        if w in s:
            return w
    return ""


# --- PDF から手がかりを取る ---------------------------------------------------

def _visual_lines(page) -> list[tuple[pymupdf.Rect, str, float]]:
    """ページの行を (見た目の位置, 文字, 文字の大きさ) で返す。回転したページも見た目の向きで。"""
    out = []
    mat = page.rotation_matrix
    data = page.get_text("dict", flags=0)
    for block in data.get("blocks", ()):
        for line in block.get("lines", ()):
            spans = line.get("spans", ())
            text = "".join(sp.get("text", "") for sp in spans)
            if not text.strip():
                continue
            size = max((sp.get("size", 0.0) for sp in spans), default=0.0)
            rect = pymupdf.Rect(line["bbox"]) * mat
            out.append((rect, text, float(size)))
    out.sort(key=lambda x: (round(x[0].y0), x[0].x0))
    return out


def _is_blank(page) -> bool:
    """小さく描いて、暗い画素がほとんどなければ白紙とみなす。"""
    w = page.rect.width
    if w <= 0:
        return False
    zoom = BLANK_SAMPLE_WIDTH / w
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False)
    samples = pix.samples
    if not samples:
        return False
    dark = len(samples) - len(bytes(samples).translate(None, bytes(range(160, 256))))
    return dark / len(samples) < BLANK_DARK_RATIO


def _ocr_lines(page) -> tuple[list[tuple[pymupdf.Rect, str, float]], bool]:
    """テキスト層のないページの上部を OCR で読む。(行, 自信のない行があるか)。"""
    from ltl_prep.core import ocr
    out, uncertain = [], False
    for ln in ocr.read_page(page, top_ratio=TOP_RATIO):
        r = pymupdf.Rect(ln.rect)
        if ln.low_confidence:
            uncertain = True
            continue   # 縦書き・かすれ等は手がかりに使わない（人かAIに回す）
        size = (r.width if ln.vertical else r.height) * 0.8   # 箱の高さから文字の大きさを見積もる
        out.append((r, ln.text, size))
    out.sort(key=lambda x: (round(x[0].y0), x[0].x0))
    return out, uncertain


def page_features(page, use_ocr: bool = False) -> PageFeatures:
    """1ページの手がかりを取る。use_ocr なら、テキスト層のないページは上部を OCR で読む。"""
    rect = page.rect
    f = PageFeatures(width=rect.width, height=rect.height)
    lines = _visual_lines(page)
    chars = sum(len(_compact(t)) for _, t, _ in lines)
    f.has_text = chars >= MIN_TEXT_CHARS
    if not f.has_text:
        f.blank = chars == 0 and _is_blank(page)
        if f.blank:
            return f
        if use_ocr:
            lines, f.ocr_uncertain = _ocr_lines(page)
            f.ocr = True
            chars = sum(len(_compact(t)) for _, t, _ in lines)
        if chars == 0:
            return f
    return _features_from_lines(f, rect, lines)


def _features_from_lines(f: PageFeatures, rect, lines) -> PageFeatures:
    h = rect.height if rect.height > 0 else 1.0
    top_limit = rect.y0 + h * TOP_RATIO
    edge_top = rect.y0 + h * EDGE_RATIO
    edge_bottom = rect.y1 - h * EDGE_RATIO
    sizes = sorted(s for _, _, s in lines if s > 0)
    body_size = sizes[len(sizes) // 2] if sizes else 0.0
    for r, text, size in lines:
        in_top = r.y0 < top_limit
        if (r.y1 <= edge_top or r.y0 >= edge_bottom) and f.page_number is None:
            f.page_number = parse_page_number(text)
        if not in_top:
            continue
        if is_stamp_text(text) and r.x0 > rect.x0 + rect.width * 0.4:
            f.stamp = True
        if _MAIL_RE.match(_norm(text)):
            f.mail_header = True
        if _DATE_RE.search(_norm(text)):
            f.date_at_top = True
        if not f.title:
            word = find_title_word(text)
            if word:
                f.title = word
            elif (body_size > 0 and size >= body_size * TITLE_SIZE_RATIO
                  and 2 <= len(_compact(text)) <= TITLE_MAX_CHARS and not is_stamp_text(text)):
                f.title = _compact(text)
                f.title_by_size = True
    tail = [t for r, t, _ in lines if r.y0 < edge_bottom or parse_page_number(t) is None]
    if tail and _compact(tail[-1]).endswith("以上"):
        f.ends_with_ijo = True
    return f


# --- 重み付け --------------------------------------------------------------

def _size_changed(a: PageFeatures, b: PageFeatures) -> str:
    if (a.width > a.height) != (b.width > b.height) and abs(a.width - a.height) > 1:
        return "用紙の向きが変わる"
    for x, y in ((a.width, b.width), (a.height, b.height)):
        if max(x, y) > 0 and abs(x - y) / max(x, y) > SIZE_TOLERANCE:
            return "用紙の大きさが変わる"
    return ""


def _level(score: float) -> str:
    if score >= LEVEL_HIGH:
        return HIGH
    if score >= LEVEL_MID:
        return MID
    return LOW


def score_pages(pages: list[PageFeatures]) -> list[SplitCandidate]:
    """各ページの手がかりから区切り候補を作る。1ページ目は常にファイルの先頭なので候補にしない。"""
    blank_ratio = (sum(1 for p in pages if p.blank) / len(pages)) if pages else 0.0
    # 白紙が多い束（両面スキャンの裏面など）では、白紙を区切りの手がかりとして弱める
    blank_weight = 0.25 if blank_ratio > 0.3 else 0.45
    out: list[SplitCandidate] = []
    for i in range(1, len(pages)):
        cur, prev = pages[i], pages[i - 1]
        if cur.blank:
            continue   # 白紙そのものは先頭にしない（次のページを見る）
        score = 0.0
        reasons: list[str] = []

        def add(w: float, why: str) -> None:
            nonlocal score
            score += w
            reasons.append(why)

        pn, ppn = cur.page_number, prev.page_number
        continues = False
        if pn is not None:
            if pn[0] == 1:
                add(0.6, "ページ番号が1に戻る")
            elif ppn is not None and pn[0] == ppn[0] + 1 and (pn[1] == ppn[1]):
                continues = True
        if ppn is not None and ppn[1] is not None and ppn[0] == ppn[1] and not (pn and pn[0] == 1):
            add(0.35, f"前のページが最後のページ（{ppn[0]}/{ppn[1]}）")
        if cur.stamp:
            add(0.6, "号証の印がある")
        if cur.mail_header:
            add(0.45, "メールの見出しがある")
        if cur.title:
            add(0.3 if cur.title_by_size else 0.45, f"上部に表題「{cur.title}」")
        if cur.date_at_top:
            add(0.15, "上部に日付")
        if prev.ends_with_ijo:
            add(0.25, "前のページが「以上」で終わる")
        # 白紙を挟んだら、白紙の手前のページと比べる
        j = i - 1
        while j > 0 and pages[j].blank:
            j -= 1
        if prev.blank:
            add(blank_weight, "前のページが白紙")
        changed = _size_changed(pages[j], cur)
        if changed:
            add(0.3, changed)
        if continues:
            score -= 0.5
            reasons.append("ページ番号が前のページの続き")
        score = max(0.0, min(1.0, score))
        if cur.ocr and reasons:
            reasons.append("文字はOCRで読み取り")
        if cur.ocr_uncertain and score > 0:
            score = min(score, LEVEL_HIGH - 0.01)   # 読めない行があるので「高」にはしない
            reasons.append("読み取りに自信のない行あり（縦書き・かすれ等）")
        if score >= LEVEL_LOW:
            out.append(SplitCandidate(page=i, score=round(score, 2), level=_level(score),
                                      reasons=tuple(reasons)))
    return out


def estimate_split_points(src: str, should_stop=lambda: False, progress=None,
                          use_ocr: bool | None = None) -> SplitEstimate:
    """PDFを読んで区切り候補を返す。元のPDFは変更しない。

    use_ocr: テキスト層のないページを OCR で読むか。None ならモデルがあるときだけ読む。

    パスワード付き・ページのない・読めないPDFは ValueError。
    should_stop() が True を返したら、そこまでの結果で返す。
    """
    src_p = Path(src).resolve()
    if not src_p.is_file():
        raise ValueError(f"ファイルが見つかりません: {src_p}")
    try:
        doc = pymupdf.open(str(src_p))
    except Exception as exc:  # PyMuPDF の読み込み失敗
        raise ValueError(f"PDFとして読み込めませんでした: {src_p.name}") from exc
    with doc:
        if doc.needs_pass or doc.is_encrypted:
            raise ValueError("パスワードで保護されたPDFのため処理できません。")
        n = doc.page_count
        if n < 1:
            raise ValueError("ページがないPDFです。")
        if use_ocr is None:
            from ltl_prep.core import ocr
            use_ocr = ocr.available()
        limit = min(n, MAX_PAGES)
        feats: list[PageFeatures] = []
        for i in range(limit):
            if should_stop():
                break
            try:
                feats.append(page_features(doc[i], use_ocr=use_ocr))
            except Exception:  # noqa: BLE001 — 読めないページは手がかりなしとして続ける
                feats.append(PageFeatures())
            if progress is not None:
                progress(i + 1, limit)
    return SplitEstimate(
        page_count=n,
        candidates=score_pages(feats),
        image_only_pages=[i for i, f in enumerate(feats) if not f.has_text],
        ocr_pages=[i for i, f in enumerate(feats) if f.ocr],
        ocr_used=bool(use_ocr),
        truncated=len(feats) < n,
    )
