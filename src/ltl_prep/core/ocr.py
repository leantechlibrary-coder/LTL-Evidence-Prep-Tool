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

REC_HEIGHT = 48            # 認識モデルの入力の高さ
REC_MAX_WIDTH = 1600       # 認識に描く1行の幅の上限（画素）
REC_BATCH = 8
LOW_CONFIDENCE = 0.80      # 行の確信度がこれ未満なら low_confidence
VERTICAL_RATIO = 1.5       # 高さ/幅 がこれ以上の箱は縦書きとみなす

# 認識モデルは数字と漢字の間などに空白を入れることがある。日本語の文字に接する空白は除く
_SPACE_NEAR_CJK = re.compile(r"(?<=[^\x00-\x7F])[ \u3000]+|[ \u3000]+(?=[^\x00-\x7F])")

_lock = threading.Lock()
_engine = None


@dataclass(frozen=True)
class OcrLine:
    text: str
    confidence: float                  # 0〜1（認識の確信度の平均）
    rect: tuple[float, float, float, float]   # ページの見た目の座標（ポイント）x0, y0, x1, y1
    vertical: bool = False
    low_confidence: bool = False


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

    # --- 検出 ---
    def detect(self, rgb):
        """RGB 画像（H×W×3 uint8）から行の箱 [(x0, y0, x1, y1, score)] を返す（画素）。"""
        np = self.np
        h, w = rgb.shape[:2]
        ph, pw = math.ceil(h / 32) * 32, math.ceil(w / 32) * 32
        img = np.full((ph, pw, 3), 255, dtype=np.uint8)   # 32の倍数まで白で埋める（縮めない）
        img[:h, :w] = rgb
        x = img[:, :, ::-1].astype(np.float32) / 255.0     # モデルは BGR で学習している
        x = (x - 0.5) / 0.5
        x = x.transpose(2, 0, 1)[None]
        prob = self.det.run(None, {self.det.get_inputs()[0].name: x})[0][0, 0, :h, :w]
        mask = prob > DET_THRESH
        # 2×2 で太らせる（use_dilation と同じ）
        mask[:-1, :] |= mask[1:, :]
        mask[:, :-1] |= mask[:, 1:]
        boxes = []
        for (y0, x0, y1, x1) in _components(mask):
            bw, bh = x1 - x0 + 1, y1 - y0 + 1
            if min(bw, bh) < 3:
                continue
            score = float(prob[y0:y1 + 1, x0:x1 + 1].mean())
            if score < DET_BOX_THRESH:
                continue
            d = bw * bh * DET_UNCLIP / (2 * (bw + bh))
            box = (max(0.0, x0 - d), max(0.0, y0 - d), min(float(w), x1 + 1 + d), min(float(h), y1 + 1 + d))
            if min(box[2] - box[0], box[3] - box[1]) < DET_MIN_SIDE:
                continue
            boxes.append((*box, score))
        boxes.sort(key=lambda b: (round(b[1] / 8), b[0]))
        return boxes[:MAX_BOXES]

    # --- 認識 ---
    def recognize(self, crops):
        """crops: 高さ REC_HEIGHT の RGB 画像の並び。[(文字, 確信度)] を返す。"""
        np = self.np
        out = []
        for i in range(0, len(crops), REC_BATCH):
            batch = crops[i:i + REC_BATCH]
            width = max(c.shape[1] for c in batch)
            x = np.zeros((len(batch), 3, REC_HEIGHT, width), dtype=np.float32)
            for j, c in enumerate(batch):
                t = c[:, :, ::-1].astype(np.float32) / 255.0
                x[j, :, :, :c.shape[1]] = ((t - 0.5) / 0.5).transpose(2, 0, 1)
            probs = self.rec.run(None, {self.rec.get_inputs()[0].name: x})[0]
            for p in probs:
                out.append(self._decode(p))
        return out

    def _decode(self, p):
        np = self.np
        idx = p.argmax(axis=1)
        conf = p.max(axis=1)
        keep = np.ones(len(idx), dtype=bool)
        keep[1:] = idx[1:] != idx[:-1]
        keep &= idx != 0
        chars = [self.chars[k] if k < len(self.chars) else "" for k in idx[keep]]
        text = _SPACE_NEAR_CJK.sub("", "".join(chars)).strip()
        score = float(conf[keep].mean()) if keep.any() else 0.0
        return text, score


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


def read_page(page, top_ratio: float = 1.0, model_dir: Path | None = None) -> list[OcrLine]:
    """ページ（pymupdf.Page）の上から top_ratio の範囲を読み、行の一覧を返す。

    座標はページの見た目（回転を反映した page.rect）のポイント。モデルがなければ RuntimeError。
    """
    if not available(model_dir):
        raise RuntimeError("OCRのモデルが見つかりません。")
    eng = _engine_for(model_dir)
    top_ratio = min(max(float(top_ratio), 0.05), 1.0)
    vis = page.rect
    clip_vis = pymupdf.Rect(vis.x0, vis.y0, vis.x1, vis.y0 + vis.height * top_ratio)
    zoom = DET_DPI / 72
    longest = max(clip_vis.width, clip_vis.height) * zoom
    if longest > DET_MAX_SIDE:
        zoom *= DET_MAX_SIDE / longest
    # get_pixmap の clip は見た目（回転後の page.rect）の座標で指定する（回転したページで確かめた）
    img = _render(page, clip_vis, zoom)
    boxes = eng.detect(img)
    if not boxes:
        return []
    crops, metas = [], []
    for x0, y0, x1, y1, _score in boxes:
        r_vis = pymupdf.Rect(clip_vis.x0 + x0 / zoom, clip_vis.y0 + y0 / zoom,
                             clip_vis.x0 + x1 / zoom, clip_vis.y0 + y1 / zoom)
        vertical = r_vis.height >= r_vis.width * VERTICAL_RATIO and r_vis.height > 20
        # 縦長の行は90度回して横書きとして読む。向きが分からないので両方向で読み、良い方を使う
        # （読めても縦書きは確信度が低い扱いにする）
        for rot in ((90, 270) if vertical else (0,)):
            crops.append(_rec_crop(page, r_vis, vertical, rot))
            metas.append((len(boxes), r_vis, vertical))
    results = eng.recognize(crops)
    best: dict[tuple, tuple[str, float, bool]] = {}
    order: list[tuple] = []
    for (_n, r_vis, vertical), (text, conf) in zip(metas, results):
        key = tuple(r_vis)
        if key not in best:
            order.append(key)
        if key not in best or conf > best[key][1]:
            best[key] = (text, conf, vertical)
    lines = []
    for key in order:
        text, conf, vertical = best[key]
        if not text:
            continue
        lines.append(OcrLine(text=text, confidence=round(conf, 3), rect=key, vertical=vertical,
                             low_confidence=vertical or conf < LOW_CONFIDENCE))
    return lines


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
