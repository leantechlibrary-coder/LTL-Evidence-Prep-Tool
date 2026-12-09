"""証拠説明書の下書き（PCの中だけ）の評価セットを作る。

正解つきの合成書類（架空の会社・人名）を作り、劣化（傾き・向き・解像度・圧縮・ノイズ・FAX風・
赤い印影・スキャナの見えない文字層）をかけた版も作る。正解は expected.csv に書く。

使い方:
  uv run python tools/eval_ocr/make_set.py <出力フォルダ> [--per-kind 2] [--conditions all]

アプリには入らない（評価用の道具）。通信はしない。
"""
from __future__ import annotations

import argparse
import csv
import random
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pymupdf

BODY = "本文の行です。ここには証拠の中身が書かれています。"
COMPANIES = ["株式会社山田商事", "合同会社みなと企画", "株式会社青葉物産", "有限会社さくら工務店",
             "株式会社東西システム", "合同会社ひかり設計", "株式会社北斗運輸", "株式会社若葉食品"]
PEOPLE = ["鈴木一郎", "佐藤花子", "高橋健太", "田中美咲", "伊藤誠", "渡辺陽子"]
KANJI_DIGITS = "〇一二三四五六七八九"
SEAL_RGB = (0xD9 / 255, 0x33 / 255, 0x3F / 255)

CONDITIONS = ("none", "skew", "rot90", "rot180", "dpi150", "jpeg", "noise", "fax", "seal", "scanlayer")


@dataclass
class Doc:
    kind: str
    pages: list[list[tuple]]                 # ページごとの [((x, y), 文字, 大きさ)]
    title: str
    date: str                                # 2024年3月15日（月だけなら 2024年3月1日）
    author: str
    remark: str = "紙を電子化"       # どれも紙のスキャンのまね（画像のPDF）
    seal_at: tuple | None = None             # 印影を重ねる位置（ページ0、x, y）
    extra: dict = field(default_factory=dict)


def _kanji_number(n: int) -> str:
    if n < 10:
        return KANJI_DIGITS[n]
    tens, ones = divmod(n, 10)
    return ("" if tens == 1 else KANJI_DIGITS[tens]) + "十" + (KANJI_DIGITS[ones] if ones else "")


def _date(rng):
    y, m, d = rng.randint(2019, 2025), rng.randint(1, 12), rng.randint(1, 28)
    if y == 2019 and m < 5:
        m = 5
    return y, m, d


def _wareki(y, m, d):
    r = y - 2018
    return f"令和{'元' if r == 1 else r}年{m}月{d}日"


def _body(y0, n=5):
    return [((72, y0 + 16 * k), BODY, 10) for k in range(n)]


def make_docs(rng: random.Random, per_kind: int) -> list[Doc]:
    docs = []
    for i in range(per_kind):
        co, co2 = rng.sample(COMPANIES, 2)
        person = rng.choice(PEOPLE)
        y, m, d = _date(rng)
        ymd = f"{y}年{m}月{d}日"
        amount = rng.choice([30000, 120000, 3000000, 452800])
        # 通知書
        docs.append(Doc("通知書", [[((400, 70), _wareki(y, m, d), 11), ((72, 100), f"{co2} 御中", 12),
                                     ((380, 130), co, 11), ((380, 148), f"代表取締役 {person}", 11),
                                     ((250, 200), "通知書", 18), *_body(240)]], "通知書", ymd, co))
        # 領収書
        docs.append(Doc("領収書", [[((250, 80), "領収書", 20), ((72, 130), f"{co2} 様", 12),
                                     ((72, 170), f"金{amount:,}円", 14), ((72, 195), "但し、業務委託料として", 11),
                                     ((72, 215), "上記正に領収いたしました。", 11), ((380, 260), _wareki(y, m, d), 11),
                                     ((380, 280), co, 11)]], "領収書", ymd, co, seal_at=(380, 280),
                        extra={"amount": amount, "addressee": co2}))
        # 請求書（支払期限が先にある）
        py, pm, pd = (y, m + 1, d) if m < 12 else (y + 1, 1, d)
        docs.append(Doc("請求書", [[((250, 70), "請求書", 20), ((360, 100), f"お支払期限 {_wareki(py, pm, pd)}", 10),
                                     ((360, 116), f"発行日 {_wareki(y, m, d)}", 10), ((72, 140), f"{co2} 御中", 12),
                                     ((360, 160), co, 11), ((72, 200), "下記のとおりご請求申し上げます。", 11),
                                     ((72, 225), f"ご請求金額 ¥{amount:,}", 13), *_body(260, 3)]],
                        "請求書", ymd, co, seal_at=(360, 160), extra={"amount": amount, "addressee": co2}))
        # 契約書（1ページ目の末尾に日付と当事者）
        docs.append(Doc("契約書", [[((200, 80), "業務委託契約書", 18), *_body(140, 8),
                                     ((72, 360), ymd, 11), ((300, 390), f"甲 {co}", 11), ((300, 420), f"乙 {co2}", 11)]],
                        "業務委託契約書", ymd, f"{co}・{co2}"))
        # 漢数字の日付の契約書
        r = y - 2018
        kdate = f"令和{'元' if r == 1 else _kanji_number(r)}年{_kanji_number(m)}月{_kanji_number(d)}日"
        docs.append(Doc("契約書漢数字", [[((200, 80), "売買契約書", 18), *_body(140, 8),
                                          ((72, 360), kdate, 11), ((300, 390), f"甲 {co}", 11),
                                          ((300, 420), f"乙 {co2}", 11)]], "売買契約書", ymd, f"{co}・{co2}"))
        # 2ページの契約書（最終ページに日付と署名）
        docs.append(Doc("契約書2頁", [[((200, 80), "賃貸借契約書", 18), *_body(140, 20)],
                                      [*_body(80, 6), ((72, 300), _wareki(y, m, d), 11),
                                       ((300, 330), f"甲 {co}", 11), ((300, 360), f"乙 {co2}", 11)]],
                        "賃貸借契約書", ymd, f"{co}・{co2}"))
        # 陳述書（個人名、末尾に署名）
        docs.append(Doc("陳述書", [[((250, 80), "陳述書", 20), *_body(130, 20),
                                     ((360, 500), _wareki(y, m, d), 11), ((360, 520), f"氏名 {person}", 11)]],
                        "陳述書", ymd, person))
        # メール
        docs.append(Doc("メール", [[((72, 70), "件名：お打合せのご連絡", 11),
                                     ((72, 88), f"差出人：{co} {person} <info@example.jp>", 11),
                                     ((72, 106), f"宛先：{co2}", 11), ((72, 124), f"送信日時：{y}/{m}/{d} 10:15", 11),
                                     *_body(160, 5)]], "", ymd, f"{co}{person}"))
        # 診断書
        hosp = rng.choice(["青葉クリニック", "みなと中央病院", "さくら整形外科医院"])
        docs.append(Doc("診断書", [[((250, 80), "診断書", 20), ((72, 130), f"氏名 {person}", 11),
                                     ((72, 150), "傷病名 頸椎捻挫", 11), *_body(180, 4),
                                     ((360, 300), _wareki(y, m, d), 11), ((360, 320), hosp, 11),
                                     ((360, 340), "医師 山本太郎", 11)]], "診断書", ymd, f"{hosp}山本太郎医師"))
        # 議事録
        docs.append(Doc("議事録", [[((250, 80), "議事録", 20), ((72, 120), f"日時 {_wareki(y, m, d)} 14時", 11),
                                     ((72, 140), f"場所 {co} 会議室", 11), *_body(170, 6)]], "議事録", ymd, co))
    return docs


def _draw(doc_spec: Doc, seal: bool) -> pymupdf.Document:
    doc = pymupdf.open()
    for lines in doc_spec.pages:
        p = doc.new_page()
        for (x, y), text, size in lines:
            p.insert_text((x, y), text, fontsize=size, fontname="japan")
    if seal and doc_spec.seal_at:
        x, y = doc_spec.seal_at
        p0 = doc[0]
        p0.draw_circle((x + 40, y - 4), 22, color=SEAL_RGB, fill=None, width=2.5, stroke_opacity=0.7)
        p0.insert_text((x + 30, y), "印", fontsize=16, fontname="japan", color=SEAL_RGB, fill_opacity=0.7)
    return doc


def _to_array(pix):
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, :pix.width * 3]
    return arr.reshape(pix.height, pix.width, 3).copy()


def _from_array(arr) -> pymupdf.Pixmap:
    arr = np.ascontiguousarray(arr.astype(np.uint8))
    return pymupdf.Pixmap(pymupdf.csRGB, arr.shape[1], arr.shape[0], arr.tobytes(), False)


def _image_pdf(src: pymupdf.Document, cond: str, rng: random.Random, corrupt_text: bool) -> pymupdf.Document:
    out = pymupdf.open()
    for page in src:
        dpi = 150 if cond == "dpi150" else 200
        zoom = dpi / 72
        mat = pymupdf.Matrix(zoom, zoom)
        if cond == "skew":
            mat = mat.prerotate(rng.choice([-5, -3, -1, 1, 3, 5]))
        elif cond == "rot90":
            mat = mat.prerotate(90)
        elif cond == "rot180":
            mat = mat.prerotate(180)
        pix = page.get_pixmap(matrix=mat, colorspace=pymupdf.csRGB, alpha=False)
        arr = _to_array(pix)
        if cond == "noise":
            arr = np.clip(arr.astype(np.float32) + np.random.default_rng(rng.randint(0, 10**6)).normal(0, 12, arr.shape),
                          0, 255)
        elif cond == "fax":
            g = arr.mean(axis=2)
            bw = np.where(g < 128, 0, 255).astype(np.uint8)
            bw = np.repeat(bw[::2], 2, axis=0)[:bw.shape[0]]
            arr = np.stack([bw] * 3, axis=2)
        pm = _from_array(arr)
        w, h = (page.rect.height, page.rect.width) if cond == "rot90" else (page.rect.width, page.rect.height)
        q = out.new_page(width=w, height=h)
        if cond == "jpeg":
            q.insert_image(q.rect, stream=pm.tobytes("jpeg", jpg_quality=30))
        else:
            q.insert_image(q.rect, pixmap=pm)
        if corrupt_text:
            # スキャナが付けた見えない文字層（2割の文字を変える）
            for b in page.get_text("dict")["blocks"]:
                for ln in b.get("lines", ()):
                    t = "".join(s["text"] for s in ln["spans"])
                    chars = list(t)
                    for k in range(len(chars)):
                        if rng.random() < 0.2 and not chars[k].isspace():
                            chars[k] = rng.choice("口工力夕八卜一取収")
                    x0, y1 = ln["bbox"][0], ln["bbox"][3]
                    q.insert_text((x0, y1 - 2), "".join(chars), fontsize=ln["spans"][0]["size"],
                                  fontname="japan", render_mode=3)
    return out


def build(out_dir: Path, per_kind: int, conditions: list[str], seed: int = 1) -> Path:
    rng = random.Random(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for n, spec in enumerate(make_docs(rng, per_kind)):
        for cond in conditions:
            name = f"{n:03d}_{spec.kind}_{cond}.pdf"
            src = _draw(spec, seal=(cond == "seal"))
            if cond == "none":
                doc = _image_pdf(src, "none", rng, False)
            elif cond == "seal":
                doc = _image_pdf(src, "none", rng, False)
            elif cond == "scanlayer":
                doc = _image_pdf(src, "none", rng, True)
            else:
                doc = _image_pdf(src, cond, rng, False)
            doc.save(str(out_dir / name))
            doc.close()
            src.close()
            rows.append({"file": name, "kind": spec.kind, "condition": cond, "title": spec.title,
                         "date": spec.date, "author": spec.author, "remark": spec.remark})
    exp = out_dir / "expected.csv"
    with exp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return exp


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--per-kind", type=int, default=2)
    ap.add_argument("--conditions", default="all")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    conds = list(CONDITIONS) if a.conditions == "all" else a.conditions.split(",")
    print(build(Path(a.out), a.per_kind, conds, a.seed))


if __name__ == "__main__":
    main()
