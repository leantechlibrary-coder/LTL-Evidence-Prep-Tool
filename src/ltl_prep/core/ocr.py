"""ローカルOCR：テキスト層のないページの文字を、PCの中だけで読む（通信しない）。

モデルは PaddleOCR の PP-OCRv6 small（検出・認識。日本語を含む多言語。Apache-2.0）の ONNX 版を
onnxruntime で動かす。前後の処理（画像の切り出し・縮小・文字の取り出し）は numpy と PyMuPDF
だけで書いた（opencv・Pillow・shapely などは入れない）。画像は PDF のページから PyMuPDF で
必要な大きさに直接描くので、画像の拡大縮小の部品が要らない。

使い方:
  - 分割の候補では、ページの上部（既定で上から3割）だけを読む（read_page(..., top_ratio=0.3)）。
  - 墨消しの候補など、ほかの機能からも同じ read_page を使う。
  - 縦書き（縦に長い行）・認識の自信が低い行は low_confidence にする。人かAIに回す目印。

モデルがない（開発中で取得していない等）ときは available() が False を返し、呼ぶ側は
OCR なしで動く。
"""
from __future__ import annotations

import math
import os
import re
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import pymupdf

# onnxruntime の公式版はテレメトリが既定でオン（Windows では Microsoft へ HTTPS で送る）。
# 読み込まれる前に環境変数で止める（送信の部品・端末IDが作られない）。exe の入口でも設定している。
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

MODEL_DIR = Path(__file__).resolve().parent.parent / "models"
DET_MODEL = "PP-OCRv6_det_small.onnx"
REC_MODEL = "PP-OCRv6_rec_small.onnx"

DET_DPI = 200              # 検出に描く解像度
DET_MAX_SIDE = 2400        # 検出に描く画像の長い辺の上限（画素）
DET_THRESH = 0.3           # 文字らしさの二値化の境目
DET_BOX_THRESH = 0.5       # 行の箱として採用する平均の文字らしさ
DET_UNCLIP = 1.6           # 箱を広げる割合（DB 法の後処理と同じ考え方）
DET_MIN_SIDE = 4           # これより細い箱は捨てる（画素）
MAX_BOXES = 300            # 1回に読む行の上限

REC_HEIGHT = 48            # 認識モデルの入力の高さ（モデルが高さを決めていればそちらを使う）
REC_MAX_WIDTH = 1600       # 認識に描く1行の幅の上限（画素）
REC_BATCH = 8
LOW_CONFIDENCE = 0.80      # 行の確信度がこれ未満なら low_confidence
LOW_CHAR_CONFIDENCE = 0.5  # 一番自信のない文字の確率がこれ未満でも low_confidence
VERTICAL_RATIO = 1.5       # 高さ/幅 がこれ以上の箱は縦書きとみなす
RETRY_CONFIDENCE = 0.90    # これ未満の行は、赤い印影を消した画像でも読み直す
FLIP_TRY_CONFIDENCE = 0.8   # 先頭の行の平均がこれ未満なら、上下逆さまでも読んで良い方を採る

# 前処理の目安
SKEW_MIN_DEG = 0.3         # これ未満の傾きは直さない
SKEW_MAX_DEG = 10.0        # これより大きい傾きは向きの問題として扱い、直さない
SMALL_TEXT_PX = 18         # 行の高さの中央値がこれ未満なら、解像度を上げて読み直す
HIGH_DPI = 300
HIGH_MAX_SIDE = 3600
SHADOW_BLOCK = 32          # 背景むらの推定の区画（画素）
SHADOW_STD = 12.0          # 区画の背景のばらつきがこれより大きいときだけ明るさをそろえる

# 認識モデルは数字と漢字の間などに空白を入れることがある。日本語の文字に接する空白は除く
_SPACE_NEAR_CJK = re.compile(r"(?<=[^\x00-\x7F])[ \u3000]+|[ \u3000]+(?=[^\x00-\x7F])")

# 日付・金額の行を解き直すときに許す字
NUMERIC_CHARS = set("0123456789０１２３４５６７８９〇一二三四五六七八九十年月日元令和平成昭RHS.,/-、円¥￥金万千百 ")
_NUMERIC_HINT = re.compile(r"(年.*月|月.*日|円|¥|￥|[0-9OolI]{2,}[/.][0-9OolI]{1,2})")
_DATE_OR_AMOUNT = re.compile(r"([0-9]{1,4}年[0-9]{1,2}月|[0-9]{4}/[0-9]{1,2}/[0-9]{1,2}|[0-9][0-9,]*円|[¥￥][0-9][0-9,]*)")


def _looks_numeric(text: str) -> bool:
    return bool(_NUMERIC_HINT.search(text)) and bool(re.search(r"[OolI]", text) or re.search(r"[0-9]", text))


def _is_date_or_amount(text: str) -> bool:
    return bool(_DATE_OR_AMOUNT.search(text)) and not re.search(r"[OolI]", text)


def _is_foreign_kanji(c: str) -> bool:
    """日本語で使わない漢字（中国の簡体字など）か。Windows の日本語（cp932。髙・﨑も入る）にも、
    JIS X 0213（頰・剝などの新しい常用漢字と、人名に使う字も入る）にもない漢字。"""
    if not c or not unicodedata.name(c, "").startswith("CJK"):
        return False
    return not (c.encode("cp932", "ignore") or c.encode("shift_jis_2004", "ignore"))


_lock = threading.Lock()
_engine = None


@dataclass(frozen=True)
class OcrLine:
    text: str
    confidence: float                  # 0〜1（認識の確信度の平均）
    rect: tuple[float, float, float, float]   # ページの見た目の座標（ポイント）x0, y0, x1, y1
    vertical: bool = False
    low_confidence: bool = False
    min_char_conf: float = 1.0         # 一番自信のない文字の確率


@dataclass(frozen=True)
class OcrParams:
    """検出の設定（評価セットで決め直すため、まとめて渡せるようにした）。"""
    dpi: int = DET_DPI
    thresh: float = DET_THRESH
    box_thresh: float = DET_BOX_THRESH
    unclip: float = DET_UNCLIP
    max_side: int = DET_MAX_SIDE


def model_paths(model_dir: Path | None = None) -> tuple[Path, Path]:
    d = Path(model_dir) if model_dir else MODEL_DIR
    return d / DET_MODEL, d / REC_MODEL


def available(model_dir: Path | None = None) -> bool:
    """モデルと onnxruntime がそろっているか。"""
    det, rec = model_paths(model_dir)
    if not (det.is_file() and rec.is_file()):
        return False
    try:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
    except ImportError:
        return False
    return True


class _Engine:
    def __init__(self, model_dir: Path | None = None):
        import numpy as np
        import onnxruntime as ort

        ort.disable_telemetry_events()   # 念のため API でも止める
        self.np = np
        det, rec = model_paths(model_dir)
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        opts.enable_cpu_mem_arena = False
        providers = ["CPUExecutionProvider"]
        self.det = ort.InferenceSession(str(det), opts, providers=providers)
        self.rec = ort.InferenceSession(str(rec), opts, providers=providers)
        meta = self.rec.get_modelmeta().custom_metadata_map
        chars = meta.get("character", "").split("\n")
        if len(chars) < 100:
            raise ValueError("認識モデルの文字表が読めません。")
        self.chars = ["", *chars, " "]   # 0 は CTC の空白（blank）
        self.foreign = [i for i, c in enumerate(self.chars) if _is_foreign_kanji(c)]

    # --- 検出 ---
    def detect(self, rgb, params: "OcrParams | None" = None, want_skew: bool = False):
        """RGB 画像（H×W×3 uint8）から行の箱 [(x0, y0, x1, y1, score)] を返す（画素）。

        want_skew なら (箱, 傾きの度数) を返す。傾きは横に長い部分の画素の分布（モーメント）から出す。
        """
        np = self.np
        params = params or OcrParams()
        h, w = rgb.shape[:2]
        ph, pw = math.ceil(h / 32) * 32, math.ceil(w / 32) * 32
        img = np.full((ph, pw, 3), 255, dtype=np.uint8)   # 32の倍数まで白で埋める（縮めない）
        img[:h, :w] = rgb
        x = img[:, :, ::-1].astype(np.float32) / 255.0     # モデルは BGR で学習している
        x = (x - 0.5) / 0.5
        x = x.transpose(2, 0, 1)[None]
        prob = self.det.run(None, {self.det.get_inputs()[0].name: x})[0][0, 0, :h, :w]
        mask = prob > params.thresh
        # 2×2 で太らせる（use_dilation と同じ）
        mask[:-1, :] |= mask[1:, :]
        mask[:, :-1] |= mask[:, 1:]
        boxes = []
        angles = []
        for (y0, x0, y1, x1) in _components(mask):
            bw, bh = x1 - x0 + 1, y1 - y0 + 1
            if min(bw, bh) < 3:
                continue
            score = float(prob[y0:y1 + 1, x0:x1 + 1].mean())
            if score < params.box_thresh:
                continue
            if want_skew and bw >= 4 * bh and bw >= 60:
                ang = _moment_angle(np, prob[y0:y1 + 1, x0:x1 + 1] > params.thresh)
                if ang is not None:
                    angles.append(ang)
            d = bw * bh * params.unclip / (2 * (bw + bh))
            box = (max(0.0, x0 - d), max(0.0, y0 - d), min(float(w), x1 + 1 + d), min(float(h), y1 + 1 + d))
            if min(box[2] - box[0], box[3] - box[1]) < DET_MIN_SIDE:
                continue
            boxes.append((*box, score))
        boxes.sort(key=lambda b: (round(b[1] / 8), b[0]))
        boxes = boxes[:MAX_BOXES]
        if want_skew:
            skew = float(np.median(angles)) if len(angles) >= 5 else 0.0
            return boxes, skew
        return boxes

    # --- 認識 ---
    def recognize(self, crops):
        """crops: 高さ REC_HEIGHT の RGB 画像の並び。[(文字, 確信度, 一番低い文字の確率)] を返す。

        幅の近い行をまとめて読む（短い行が長い行に合わせて余白で埋まらないように）。結果は元の順に戻す。
        日付・金額らしい行は、数字と年月日などの字だけを許して解き直す（「2O24年」→「2024年」）。
        """
        np = self.np
        order = sorted(range(len(crops)), key=lambda k: crops[k].shape[1])
        out: list = [None] * len(crops)
        for i in range(0, len(order), REC_BATCH):
            idxs = order[i:i + REC_BATCH]
            batch = [crops[k] for k in idxs]
            width = max(c.shape[1] for c in batch)
            x = np.zeros((len(batch), 3, REC_HEIGHT, width), dtype=np.float32)
            for j, c in enumerate(batch):
                t = c[:, :, ::-1].astype(np.float32) / 255.0
                x[j, :, :, :c.shape[1]] = ((t - 0.5) / 0.5).transpose(2, 0, 1)
            probs = self.rec.run(None, {self.rec.get_inputs()[0].name: x})[0]
            for k, p in zip(idxs, probs):
                out[k] = self._decode_best(p)
        return out

    def _decode_best(self, p):
        text, score, low = self._decode(p)
        if _looks_numeric(text):
            alt = self._decode(p, allowed=self._numeric_ids())
            if alt[0] and _is_date_or_amount(alt[0]) and not _is_date_or_amount(text) and alt[1] >= score - 0.05:
                return alt
        return text, score, low

    def _numeric_ids(self):
        if getattr(self, "_num_ids", None) is None:
            self._num_ids = {i for i, c in enumerate(self.chars) if c and c in NUMERIC_CHARS}
        return self._num_ids

    def _decode(self, p, allowed=None):
        """文字の確率の並びから、文字・確信度・一番低い文字の確率を出す。

        モデルは中国語も読むので、日本語にない漢字は選ばず、次にありそうな字を採る（「說」→「説」）。
        そこで「字がない」（0番）を選ぶと字が黙って消えるので、選ばせない。
        """
        np = self.np
        p = p.copy()
        p[np.isin(p.argmax(axis=1), self.foreign), 0] = 0.0
        p[:, self.foreign] = 0.0
        if allowed is not None:
            mask = np.full(p.shape[1], -1.0, dtype=p.dtype)
            ids = [i for i in allowed if i < p.shape[1]] + [0]
            mask[ids] = 0.0
            p = np.where(mask[None, :] < 0, 0.0, p)
        idx = p.argmax(axis=1)
        conf = p.max(axis=1)
        keep = np.ones(len(idx), dtype=bool)
        keep[1:] = idx[1:] != idx[:-1]
        keep &= idx != 0
        chars = [self.chars[k] if k < len(self.chars) else "" for k in idx[keep]]
        text = _SPACE_NEAR_CJK.sub("", "".join(chars)).strip()
        score = float(conf[keep].mean()) if keep.any() else 0.0
        low = float(conf[keep].min()) if keep.any() else 0.0
        return text, score, low


def _moment_angle(np, m):
    """二値の部分画像の、画素の分布の傾き（度。右下がりが正）。"""
    ys, xs = np.nonzero(m)
    if len(xs) < 20:
        return None
    xs = xs - xs.mean()
    ys = ys - ys.mean()
    mu20, mu02, mu11 = (xs * xs).mean(), (ys * ys).mean(), (xs * ys).mean()
    return math.degrees(0.5 * math.atan2(2 * mu11, mu20 - mu02))


def projection_skew(rgb, max_deg: float = SKEW_MAX_DEG, step: float = 0.25) -> float:
    """行の並びを水平に直すために回す角度（度。_render_full の angle に渡す値）を、横方向の濃さの分布から推す。

    傾いた行どうしがつながって検出の箱が少ないときに使う。角度ごとに、暗い画素を
    その角度で横に投影した行ごとの数を数え、山と谷がいちばん鋭い角度を採る。
    """
    import numpy as np
    g = rgb.mean(axis=2) if rgb.ndim == 3 else rgb
    s = max(1, int(max(g.shape) / 1000))
    g = g[::s, ::s]
    ys, xs = np.nonzero(g < 128)
    if len(xs) < 200:
        return 0.0
    xs = xs - g.shape[1] / 2
    best, best_score = 0.0, -1.0
    n = int(round(max_deg / step))
    for k in range(-n, n + 1):
        a = k * step
        rows = np.round(ys - xs * math.tan(math.radians(a))).astype(np.int64)
        rows -= rows.min()
        hist = np.bincount(rows).astype(np.float64)
        score = float(np.sum(np.diff(hist) ** 2))
        if score > best_score:
            best, best_score = -a, score
    return best


def drop_red(rgb):
    """赤い印影（朱肉）の画素を白にする。印影の下の黒い文字は残る。"""
    import numpy as np
    a = rgb.astype(np.int16)
    r, g, b = a[:, :, 0], a[:, :, 1], a[:, :, 2]
    red = (r > 150) & (r - g > 60) & (r - b > 60)
    out = rgb.copy()
    out[red] = 255
    return out


def red_fraction(rgb) -> float:
    import numpy as np
    if rgb.size == 0:
        return 0.0
    a = rgb.astype(np.int16)
    r, g, b = a[:, :, 0], a[:, :, 1], a[:, :, 2]
    return float(((r > 150) & (r - g > 60) & (r - b > 60)).mean())


def normalize_background(rgb):
    """影・背景むら（スマホ撮影・綴じ目）を弱める。区画ごとの明るさの最大を背景とみなして割る。

    背景のばらつきが小さいページ（ふつうのスキャン）では何もしない。白黒の二値化はしない。
    """
    import numpy as np
    h, w = rgb.shape[:2]
    bs = SHADOW_BLOCK
    gh, gw = max(1, h // bs), max(1, w // bs)
    gray = rgb.mean(axis=2)
    blocks = gray[:gh * bs, :gw * bs].reshape(gh, bs, gw, bs).max(axis=(1, 3))
    if blocks.std() <= SHADOW_STD:
        return rgb
    ys = np.minimum(np.arange(h) // bs, gh - 1)
    xs = np.minimum(np.arange(w) // bs, gw - 1)
    bg = np.maximum(blocks[ys][:, xs], 1.0)
    out = rgb.astype(np.float32) * (255.0 / bg)[:, :, None]
    return np.clip(out, 0, 255).astype(np.uint8)


def _components(mask):
    """二値画像のつながった部分の外接矩形 (y0, x0, y1, x1) を返す（8近傍）。

    行ごとの連続区間（ラン）をつなぎ合わせる方法で、numpy 以外の部品を使わない。
    """
    import numpy as np

    parent: list[int] = []

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    runs = []          # (y, x0, x1)
    prev: list[tuple[int, int, int]] = []   # 前の行の (x0, x1, id)
    for y in range(mask.shape[0]):
        row = mask[y]
        if not row.any():
            prev = []
            continue
        d = np.diff(np.concatenate(([0], row.view(np.uint8), [0])).astype(np.int8))
        starts = np.flatnonzero(d == 1)
        ends = np.flatnonzero(d == -1) - 1
        cur = []
        k = 0
        for s, e in zip(starts.tolist(), ends.tolist()):
            rid = len(runs)
            runs.append((y, s, e))
            parent.append(rid)
            while k < len(prev) and prev[k][1] < s - 1:
                k += 1
            m = k
            while m < len(prev) and prev[m][0] <= e + 1:
                ra, rb = find(rid), find(prev[m][2])
                if ra != rb:
                    parent[ra] = rb
                m += 1
            cur.append((s, e, rid))
        prev = cur
    boxes: dict[int, list[int]] = {}
    for rid, (y, s, e) in enumerate(runs):
        r = find(rid)
        b = boxes.get(r)
        if b is None:
            boxes[r] = [y, s, y, e]
        else:
            b[0] = min(b[0], y)
            b[1] = min(b[1], s)
            b[2] = max(b[2], y)
            b[3] = max(b[3], e)
    return [tuple(b) for b in boxes.values()]


def _engine_for(model_dir: Path | None = None) -> _Engine:
    global _engine
    with _lock:
        if _engine is None or model_dir is not None:
            eng = _Engine(model_dir)
            if model_dir is not None:
                return eng
            _engine = eng
        return _engine


def _render(page, clip, zoom, rotate=0):
    import numpy as np
    mat = pymupdf.Matrix(zoom, zoom).prerotate(rotate)
    pix = page.get_pixmap(matrix=mat, clip=clip, colorspace=pymupdf.csRGB, alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, :pix.width * 3]
    return arr.reshape(pix.height, pix.width, 3)


def _render_full(page, clip, zoom, angle=0.0):
    """clip を zoom 倍・angle 度回して描く。(画像, 画素→ページ座標の行列) を返す。"""
    import numpy as np
    mat = pymupdf.Matrix(zoom, zoom).prerotate(angle)
    pix = page.get_pixmap(matrix=mat, clip=clip, colorspace=pymupdf.csRGB, alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, :pix.width * 3]
    return arr.reshape(pix.height, pix.width, 3).copy(), (pix.x, pix.y)


def read_page(page, top_ratio: float = 1.0, model_dir: Path | None = None,
              y_range: tuple[float, float] | None = None, params: OcrParams | None = None,
              fix_orientation: bool = True) -> list[OcrLine]:
    """ページ（pymupdf.Page）の上下の範囲（y_range。既定は上から top_ratio）を読み、行の一覧を返す。

    座標はページの見た目（回転を反映した page.rect）のポイント。モデルがなければ RuntimeError。
    前処理（どれも画像はメモリの上だけで扱い、元のPDFは変えない）:
      - 影・背景むらがあれば明るさをそろえる
      - 文字が小さければ解像度を上げて読み直す
      - 1〜10度の傾きは、回して描き直してから読む
      - 縦長の行ばかり・確信度が低すぎるときは、90・180・270度回して読み、良い向きを採る
      - 自信の低い行は、赤い印影を消した画像でも読み直す
    傾き・向きを直したときの座標は、直した向きでの位置をページの大きさに合わせたもの。
    """
    if not available(model_dir):
        raise RuntimeError("OCRのモデルが見つかりません。")
    eng = _engine_for(model_dir)
    params = params or OcrParams()
    if y_range is None:
        y_range = (0.0, min(max(float(top_ratio), 0.05), 1.0))
    y0r, y1r = max(0.0, y_range[0]), min(1.0, y_range[1])
    if y1r - y0r < 0.05:
        y1r = min(1.0, y0r + 0.05)
    vis = page.rect
    clip = pymupdf.Rect(vis.x0, vis.y0 + vis.height * y0r, vis.x1, vis.y0 + vis.height * y1r)

    def zoom_for(dpi, max_side):
        z = dpi / 72
        longest = max(clip.width, clip.height) * z
        return z * (max_side / longest) if longest > max_side else z

    zoom = zoom_for(params.dpi, params.max_side)
    img, _ = _render_full(page, clip, zoom)
    img = normalize_background(img)
    boxes, skew = eng.detect(img, params, want_skew=True)
    if boxes:
        heights = sorted(b[3] - b[1] for b in boxes if (b[2] - b[0]) > (b[3] - b[1]))
        if heights and heights[len(heights) // 2] < SMALL_TEXT_PX and params.dpi < HIGH_DPI:
            zoom = zoom_for(HIGH_DPI, HIGH_MAX_SIDE)     # 小さい文字：解像度を上げて読み直す
            img, _ = _render_full(page, clip, zoom)
            img = normalize_background(img)
            boxes, skew = eng.detect(img, params, want_skew=True)
    if not boxes:
        return []

    angle = skew if SKEW_MIN_DEG <= abs(skew) <= SKEW_MAX_DEG else 0.0
    if angle == 0.0 and len(boxes) < 8:
        proj = projection_skew(img)       # 傾いた行がつながって箱が少ない：濃さの分布から推す
        angle = proj if SKEW_MIN_DEG <= abs(proj) <= SKEW_MAX_DEG else 0.0
    lines = _read_at(page, clip, eng, params, zoom, angle, boxes if angle == 0 else None, img)
    if not fix_orientation:
        return lines
    n_vert = sum(1 for ln in lines if ln.vertical)
    n_hor = len(lines) - n_vert
    head = [ln.confidence for ln in lines if not ln.vertical][:10]
    tries = []
    if len(lines) >= 3 and n_vert >= 2 * max(n_hor, 1):
        tries = [90, 270]
    elif head and sum(head) / len(head) < FLIP_TRY_CONFIDENCE:
        tries = [180]
    best, best_score = lines, _quality(lines)
    for rot in tries:
        cand = _read_at(page, clip, eng, params, zoom, float(rot), None, None)
        q = _quality(cand)
        if q > best_score:
            best, best_score = cand, q
    return best


def _quality(lines: list[OcrLine]) -> float:
    hor = [ln for ln in lines if not ln.vertical]
    if not hor:
        return 0.0
    return sum(ln.confidence for ln in hor) / len(hor) * min(1.0, len(hor) / 5)


def _read_at(page, clip, eng, params, zoom, angle, boxes, img) -> list[OcrLine]:
    """angle 度回した向きで読む。angle が0なら、各行をPDFから高さ48で描き直して読む（今までどおり）。"""
    np = eng.np
    if angle == 0:
        if boxes is None:
            img, _ = _render_full(page, clip, zoom)
            img = normalize_background(img)
            boxes = eng.detect(img, params)
        crops, metas = [], []
        for x0, y0, x1, y1, _score in boxes:
            r_vis = pymupdf.Rect(clip.x0 + x0 / zoom, clip.y0 + y0 / zoom,
                                 clip.x0 + x1 / zoom, clip.y0 + y1 / zoom)
            sub = img[int(y0):int(y1) + 1, int(x0):int(x1) + 1]
            if red_fraction(sub) >= 0.5:
                continue                     # 印影だけの箱
            vertical = r_vis.height >= r_vis.width * VERTICAL_RATIO and r_vis.height > 20
            # 縦長の行は90度回して横書きとして読む。向きが分からないので両方向で読み、良い方を使う
            for rot in ((90, 270) if vertical else (0,)):
                crops.append(_rec_crop(page, r_vis, vertical, rot))
                metas.append((tuple(r_vis), vertical))
        return _recognize_lines(eng, crops, metas)

    # 回して描いた画像から切り出す（スキャン画像のページ。認識用に検出の2倍の細かさで描く）
    rzoom = min(zoom * 2, 4000 / max(clip.width, clip.height))
    big, _ = _render_full(page, clip, rzoom, angle)
    big = normalize_background(big)
    f = zoom / rzoom
    small = big[::max(1, round(1 / f)), ::max(1, round(1 / f))] if f < 1 else big
    sf = small.shape[1] / big.shape[1]
    boxes = eng.detect(small, params)
    H, W = big.shape[:2]
    crops, metas = [], []
    for x0, y0, x1, y1, _score in boxes:
        bx0, by0, bx1, by1 = (int(x0 / sf), int(y0 / sf), int(x1 / sf) + 1, int(y1 / sf) + 1)
        sub = big[max(0, by0):min(H, by1), max(0, bx0):min(W, bx1)]
        if sub.size == 0 or red_fraction(sub) >= 0.5:
            continue
        # 直した向きでの位置を、ページの大きさに合わせる
        rect = (clip.x0 + bx0 / W * clip.width, clip.y0 + by0 / H * clip.height,
                clip.x0 + bx1 / W * clip.width, clip.y0 + by1 / H * clip.height)
        vertical = (by1 - by0) >= (bx1 - bx0) * VERTICAL_RATIO and (by1 - by0) > 20 / f
        for rot in ((90, 270) if vertical else (0,)):
            crops.append(_resize_h(np.rot90(sub, k=rot // 90) if rot else sub))
            metas.append((rect, vertical))
    return _recognize_lines(eng, crops, metas)


def _recognize_lines(eng, crops, metas) -> list[OcrLine]:
    if not crops:
        return []
    results = eng.recognize(crops)
    # 自信の低い行は、赤い印影を消した切り出しでも読み直し、確信度の高い方を採る
    retry = [i for i, r in enumerate(results) if r[1] < RETRY_CONFIDENCE and red_fraction(crops[i]) > 0.005]
    if retry:
        again = eng.recognize([drop_red(crops[i]) for i in retry])
        for i, r in zip(retry, again):
            if r[0] and r[1] > results[i][1]:
                results[i] = r
    best: dict[tuple, tuple] = {}
    order: list[tuple] = []
    for (key, vertical), (text, conf, low) in zip(metas, results):
        if key not in best:
            order.append(key)
        if key not in best or conf > best[key][1]:
            best[key] = (text, conf, vertical, low)
    lines = []
    for key in order:
        text, conf, vertical, low = best[key]
        if not text:
            continue
        lines.append(OcrLine(text=text, confidence=round(conf, 3), rect=key, vertical=vertical,
                             low_confidence=vertical or conf < LOW_CONFIDENCE or low < LOW_CHAR_CONFIDENCE,
                             min_char_conf=round(low, 3)))
    return lines


def _resize_h(crop):
    """切り出しを高さ REC_HEIGHT に縮める・伸ばす（線形補間。横幅は REC_MAX_WIDTH まで）。"""
    import numpy as np
    h, w = crop.shape[:2]
    if h == 0 or w == 0:
        return np.full((REC_HEIGHT, 8, 3), 255, dtype=np.uint8)
    nw = max(8, min(REC_MAX_WIDTH, int(round(w * REC_HEIGHT / h))))
    ys = np.linspace(0, h - 1, REC_HEIGHT)
    xs = np.linspace(0, w - 1, nw)
    y0 = np.floor(ys).astype(int)
    x0 = np.floor(xs).astype(int)
    y1 = np.minimum(y0 + 1, h - 1)
    x1 = np.minimum(x0 + 1, w - 1)
    wy = (ys - y0)[:, None, None]
    wx = (xs - x0)[None, :, None]
    c = crop.astype(np.float32)
    top = c[y0][:, x0] * (1 - wx) + c[y0][:, x1] * wx
    bot = c[y1][:, x0] * (1 - wx) + c[y1][:, x1] * wx
    return np.clip(top * (1 - wy) + bot * wy, 0, 255).astype(np.uint8)


def _rec_crop(page, r_vis, vertical: bool, rot: int):
    """1行を高さ REC_HEIGHT で描く（縦長の行は rot 度回して横長にする）。"""
    side = r_vis.width if vertical else r_vis.height
    z = REC_HEIGHT / side if side > 0 else 1.0
    long_side = (r_vis.height if vertical else r_vis.width) * z
    if long_side > REC_MAX_WIDTH:
        z *= REC_MAX_WIDTH / long_side
    crop = _render(page, r_vis, z, rotate=rot)
    return crop if crop.shape[0] == REC_HEIGHT else _fit_height(crop)


def _fit_height(crop):
    """高さが REC_HEIGHT からずれた切り出しを、最近傍で高さを合わせる（数画素の丸めの差だけ）。"""
    import numpy as np
    h, w = crop.shape[:2]
    if h == 0 or w == 0:
        return np.full((REC_HEIGHT, 8, 3), 255, dtype=np.uint8)
    ys = (np.arange(REC_HEIGHT) * h / REC_HEIGHT).astype(int)
    nw = max(8, int(round(w * REC_HEIGHT / h)))
    xs = (np.arange(nw) * w / nw).astype(int)
    return crop[ys][:, xs]
