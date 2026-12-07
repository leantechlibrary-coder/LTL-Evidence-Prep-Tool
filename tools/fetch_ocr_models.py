"""ローカルOCRのモデル（PP-OCRv6 small の検出・認識。ONNX）を取ってきて src/ltl_prep/models/ に置く。

モデルは PyPI の rapidocr のホイールに入っているものを使う（PaddleOCR の公式モデルを ONNX にしたもの。
Apache-2.0）。rapidocr のパッケージそのものはアプリに入れない（requests・opencv などを引き込むため）。

- 取ってくるホイールと各モデルは SHA-256 で固定し、違えば止める（すり替え・取り違え防止）。
- モデルの版を上げるときは、ここの WHEEL_* と MODELS の値を書き換え、docs/notes.md に理由を書く。
- ビルド（packaging/build.ps1）と CI のテストの前に実行する。アプリ自体は通信しない。

使い方:
    uv run python tools/fetch_ocr_models.py           # 取ってくる（置いてあり、ハッシュが合えば何もしない）
    uv run python tools/fetch_ocr_models.py --wheel <ホイールのパス>   # 手元のホイールから取り出す
"""
from __future__ import annotations

import argparse
import hashlib
import io
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src" / "ltl_prep" / "models"

WHEEL_NAME = "rapidocr-3.10.0-py3-none-any.whl"
WHEEL_URL = ("https://files.pythonhosted.org/packages/59/07/"
             "203065283bba0c5e9c10af3602dc25ab3e59ee54dc2d1d22c8faeabf5ed8/" + WHEEL_NAME)
WHEEL_SHA256 = "2fc34e26cd0f48514804a94f8832283039c7334076bff60768b1fed9ad068050"

# ホイールの中のパス → (置く名前, SHA-256)。ライセンス文書はハッシュを確かめずにそのまま置く
MODELS = {
    "rapidocr/models/PP-OCRv6_det_small.onnx":
        ("PP-OCRv6_det_small.onnx", "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f"),
    "rapidocr/models/PP-OCRv6_rec_small.onnx":
        ("PP-OCRv6_rec_small.onnx", "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884"),
}
LICENSES = {
    "rapidocr-3.10.0.dist-info/licenses/MODEL_LICENSES.md": "MODEL_LICENSES.md",
    "rapidocr-3.10.0.dist-info/licenses/LICENSE": "LICENSE-Apache-2.0.txt",
}
SOURCE_NOTE = "SOURCE.txt"
MAX_WHEEL_BYTES = 64 * 1024 * 1024


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def up_to_date() -> bool:
    for _src, (name, digest) in MODELS.items():
        p = OUT / name
        if not p.is_file() or sha256(p.read_bytes()) != digest:
            return False
    return all((OUT / n).is_file() for n in LICENSES.values())


def download() -> bytes:
    req = urllib.request.Request(WHEEL_URL, headers={"User-Agent": "fetch-ocr-models"})
    with urllib.request.urlopen(req, timeout=120) as r:   # noqa: S310 — 固定の https の宛先
        data = r.read(MAX_WHEEL_BYTES + 1)
    if len(data) > MAX_WHEEL_BYTES:
        raise SystemExit("ホイールが大きすぎます。")
    return data


def extract(wheel: bytes) -> None:
    if sha256(wheel) != WHEEL_SHA256:
        raise SystemExit(f"{WHEEL_NAME} のハッシュが合いません。取りやめました。")
    OUT.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(wheel)) as z:
        for src, (name, digest) in MODELS.items():
            data = z.read(src)
            if sha256(data) != digest:
                raise SystemExit(f"{name} のハッシュが合いません。取りやめました。")
            (OUT / name).write_bytes(data)
        for src, name in LICENSES.items():
            (OUT / name).write_bytes(z.read(src))
    (OUT / SOURCE_NOTE).write_text(
        "PaddleOCR PP-OCRv6 small（検出・認識）の ONNX モデル。Apache-2.0。\n"
        f"取得元: PyPI {WHEEL_NAME}（SHA-256 {WHEEL_SHA256}）\n"
        "取り出し: tools/fetch_ocr_models.py\n", encoding="utf-8", newline="\n")


def main() -> int:
    # Windows の既定のコンソール（cp1252 など）でも日本語の表示で落ちないようにする
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--wheel", type=Path, help="手元にある rapidocr のホイール")
    args = ap.parse_args()
    if not args.wheel and up_to_date():
        print("OCRのモデルは取得済みです。")
        return 0
    extract(args.wheel.read_bytes() if args.wheel else download())
    print(f"OCRのモデルを置きました: {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
