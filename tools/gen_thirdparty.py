"""第三者ライセンス一覧（THIRDPARTY_LICENSES.txt）を作る。

Windows 版に同梱されるライブラリを uv.lock から割り出し、各ライブラリが配布物に入れている
ライセンス文書をそのまま並べる。手で書くと版の更新漏れが出るので、必ずこのスクリプトで作る。

使い方（ビルドに使う Windows の環境で実行する）:
    uv run python tools/gen_thirdparty.py
別の場所に入れたライブラリから作るとき（Linux で Windows 用を入れた場合など）:
    uv run python tools/gen_thirdparty.py --site <site-packages のパス>

版が uv.lock と違う、ライセンス文書がない、などのときは書き出さずに止まる。
"""

from __future__ import annotations

import argparse
import email.parser
import re
import sys
import sysconfig
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "uv.lock"
PKG = ROOT / "src" / "ltl_prep"
OUT_DIR = PKG / "licenses"
OUT = OUT_DIR / "THIRDPARTY_LICENSES.txt"
PROJECT = "ltl-evidence-prep"

# Windows x64 の CPython 3.14 として依存の条件（marker）を評価する
WINDOWS_ENV = {
    "sys_platform": "win32",
    "platform_system": "Windows",
    "os_name": "nt",
    "platform_machine": "AMD64",
    "implementation_name": "cpython",
    "platform_python_implementation": "CPython",
    "python_version": "3.14",
    "python_full_version": "3.14.0",
    "extra": "",
}

TEXTS = ROOT / "tools" / "license_texts"

# Python に同梱され、このアプリが使う C のライブラリ（CPython の LICENSE.txt には含まれない）。
# (キー, 表示名, ライセンス, 使う場面, 版を返す式)。原文は tools/license_texts/<キー>.txt。
# exe に入っている C 拡張との対応は tools/check_bundle.py で確かめる。
PYTHON_C_LIBS = (
    ("openssl", "OpenSSL", "Apache-2.0", "AIとの HTTPS 通信（ssl, hashlib）", "ssl.OPENSSL_VERSION"),
    ("expat", "Expat", "MIT", "XML の読み書き（xlsx・docx）", "pyexpat.EXPAT_VERSION"),
    ("libffi", "libffi", "MIT", "Windows 資格情報マネージャーの呼び出し（ctypes）", ""),
    ("zlib", "zlib", "Zlib", "zip の読み書き（xlsx・docx）", "zlib.ZLIB_RUNTIME_VERSION"),
    ("bzip2", "bzip2", "bzip2-1.0.6", "zip の読み書き（標準ライブラリの zipfile が読み込む）", ""),
    ("xz", "liblzma（XZ Utils）", "0BSD", "zip の読み書き（標準ライブラリの zipfile が読み込む）", ""),
    ("mpdecimal", "mpdecimal", "BSD-2-Clause", "十進数演算（標準ライブラリの decimal。openpyxl 等が読み込む）", "decimal.__libmpdec_version__"),
    ("zstd", "Zstandard", "BSD-3-Clause", "zip の読み書き（標準ライブラリの zipfile が読み込む）", "compression.zstd.zstd_version_info"),
)

# ライセンス文書を dist-info に入れていないパッケージ。パッケージのフォルダの中の文書を使う
# （onnxruntime はフォルダ直下に LICENSE・ThirdPartyNotices.txt・Privacy.md を置いている）
PACKAGE_LICENSE_FILES = {
    "onnxruntime": ("onnxruntime/LICENSE", "onnxruntime/ThirdPartyNotices.txt", "onnxruntime/Privacy.md"),
}
# ライセンス文書を同梱していないパッケージ。原文は tools/license_texts/<名前>.txt に置く
LICENSE_TEXT_FILES = {
    "flatbuffers": "apache-2.0",
}
MODELS = PKG / "models"

LICENSE_FILE = re.compile(r"^(LICEN[CS]E|COPYING|NOTICE)", re.IGNORECASE)
RULE = "=" * 78

# 二重ライセンスなど、このソフトでどのライセンスで使っているかを明記したいもの
LICENSE_OVERRIDE = {
    "pymupdf-lite": "AGPL-3.0（Artifex の商用ライセンスとの二重ライセンス。このソフトは AGPL で利用）",
}


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def windows_runtime_packages(lock_path: Path = LOCK) -> dict[str, str]:
    """uv.lock から、Windows 版の実行時に入るパッケージ {正規化名: 版} を返す（本体は除く）。"""
    from packaging.markers import Marker

    lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    by_name = {normalize(p["name"]): p for p in lock["package"]}
    result: dict[str, str] = {}
    todo = [normalize(PROJECT)]
    seen: set[str] = set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        pkg = by_name[name]
        if name != normalize(PROJECT):
            result[name] = pkg["version"]
        for dep in pkg.get("dependencies", []):   # 開発用（dev-dependencies）はたどらない
            marker = dep.get("marker")
            if marker and not Marker(marker).evaluate(WINDOWS_ENV):
                continue
            todo.append(normalize(dep["name"]))
    return dict(sorted(result.items()))


@dataclass
class Dist:
    name: str
    version: str
    license: str
    url: str
    files: list[Path]


def find_dists(site: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for d in site.glob("*.dist-info"):
        meta = d / "METADATA"
        if meta.is_file():
            msg = email.parser.Parser().parsestr(meta.read_text(encoding="utf-8"), headersonly=True)
            found[normalize(msg["Name"])] = d
    return found


def read_dist(dist_info: Path) -> Dist:
    msg = email.parser.Parser().parsestr(
        (dist_info / "METADATA").read_text(encoding="utf-8"), headersonly=True)
    lic = msg.get("License-Expression") or ""
    if not lic:
        raw = (msg.get("License") or "").strip()
        lic = raw if raw and "\n" not in raw and len(raw) < 100 else ""
    if not lic:
        classifiers = [c.split("::")[-1].strip() for c in msg.get_all("Classifier") or []
                       if c.startswith("License ::")]
        lic = ", ".join(classifiers)
    url = msg.get("Home-page") or ""
    if not url:
        for pu in msg.get_all("Project-URL") or []:
            label, _, link = pu.partition(",")
            if label.strip().lower() in ("source", "homepage"):
                url = link.strip()
                break
    # licenses/ フォルダ（PEP 639）の中は名前を問わず、外は LICENSE・COPYING 等の名前のものを拾う
    files = sorted(
        (p for p in dist_info.rglob("*") if p.is_file()
         and (LICENSE_FILE.match(p.name) or "licenses" in p.relative_to(dist_info).parts[:-1])),
        key=lambda p: p.relative_to(dist_info).as_posix())
    name = normalize(msg["Name"])
    site = dist_info.parent
    for rel in PACKAGE_LICENSE_FILES.get(name, ()):
        if (site / rel).is_file():
            files.append(site / rel)
    if name in LICENSE_TEXT_FILES and not files:
        files.append(TEXTS / f"{LICENSE_TEXT_FILES[name]}.txt")
    # COPYING が「licenses/ の文書を見よ」だけのとき（PyMuPDF）でも、本文は licenses/ 側で拾える
    lic = LICENSE_OVERRIDE.get(normalize(msg["Name"]), lic)
    return Dist(msg["Name"], msg["Version"], lic or "（記載なし）", url, files)


def python_license() -> Path:
    for p in (Path(sysconfig.get_path("stdlib")) / "LICENSE.txt",
              Path(sys.base_prefix) / "LICENSE.txt"):
        if p.is_file():
            return p
    raise SystemExit("Python 本体のライセンス文書（LICENSE.txt）が見つかりません。")


def c_lib_version(expr: str) -> str:
    """ビルドに使う Python に入っている版を読む。読めなければ空。"""
    if not expr:
        return ""
    import importlib
    mod, _, attr = expr.rpartition(".")
    try:
        value = getattr(importlib.import_module(mod), attr)
    except (ImportError, AttributeError):
        return ""
    return ".".join(map(str, value)) if isinstance(value, tuple) else str(value)


def section(title: str, lines: list[str], body_files: list[tuple[str, str]]) -> str:
    out = [RULE, title, RULE, *lines, ""]
    for label, text in body_files:
        out += [f"--- {label} ---", "", text.rstrip(), ""]
    return "\n".join(out) + "\n"


def build(site: Path) -> str:
    expected = windows_runtime_packages()
    installed = find_dists(site)
    problems = []
    dists: list[Dist] = []
    for name, version in expected.items():
        if name not in installed:
            problems.append(f"{name} {version} が {site} に入っていません")
            continue
        d = read_dist(installed[name])
        if d.version != version:
            problems.append(f"{name} の版が違います（uv.lock: {version} / 入っているもの: {d.version}）")
        if not d.files:
            problems.append(f"{name} にライセンス文書がありません")
        dists.append(d)
    if problems:
        raise SystemExit("書き出しをやめました:\n  " + "\n  ".join(problems))

    py = python_license()
    head = [
        "LTL 書証準備ツール　第三者ライセンス一覧",
        "",
        "このソフトには、次のソフトウェアが含まれています。各ソフトウェアの著作権は各権利者に帰属し、",
        "それぞれのライセンスに従って利用・再配布しています。各ライセンスの全文は後に続きます。",
        "",
        f"  Python {sys.version.split()[0]}  ―  Python Software Foundation License",
    ]
    for key, name, lic, _use, _ver in PYTHON_C_LIBS:
        head.append(f"    （Python に同梱）{name}  ―  {lic}")
    for d in dists:
        head.append(f"  {d.name} {d.version}  ―  {d.license}")
    head += [
        "  LTL Evidence Sans（Noto Sans CJK JP のサブセット）  ―  SIL Open Font License 1.1",
        "  PaddleOCR PP-OCRv6 small（検出・認識）の ONNX モデル  ―  Apache-2.0",
        "",
        "このファイルは tools/gen_thirdparty.py で作っています。手で編集しないでください。",
        "",
    ]

    parts = ["\n".join(head) + "\n"]
    parts.append(section(
        f"Python {sys.version.split()[0]}",
        ["https://www.python.org/"],
        [(py.name, py.read_text(encoding="utf-8", errors="replace"))]))
    for key, name, lic, use, ver in PYTHON_C_LIBS:
        version = c_lib_version(ver)
        if key == "zlib" and "zlib-ng" in version:
            # Windows 版の Python は zlib 互換の zlib-ng を使う（ライセンスは同じ型、著作権表示が違う）
            key, name = "zlib-ng", "zlib-ng"
        print(f"  {name}: {version or '（版は読めない）'}")   # ビルドのログで実際の版を確かめるため
        notes = [f"Python に同梱。このソフトでの用途：{use}"]
        if version:
            notes.append(f"ビルドに使った Python に入っている版：{version}")
        parts.append(section(f"{name}  ({lic})", notes,
                             [("LICENSE", (TEXTS / f"{key}.txt").read_text(encoding="utf-8"))]))
    for d in dists:
        notes = [d.url] if d.url else []
        key = normalize(d.name)
        if key == "pyqt6-qt6":
            notes.append("Qt に含まれる第三者コンポーネントのライセンスは次の場所に一覧があります:")
            notes.append("https://doc.qt.io/qt-6/licenses-used-in-qt.html")
        if key == "onnxruntime":
            notes.append("このソフトはテレメトリを止めて使っています（ORT_DISABLE_TELEMETRY=1 と")
            notes.append("disable_telemetry_events()）。Privacy.md は onnxruntime 同梱の原文です。")
        if key == "pymupdf-lite":
            notes.append("PyMuPDF は MuPDF を含みます。MuPDF に含まれる第三者コンポーネントの")
            notes.append("ライセンスは MuPDF のソース（thirdparty フォルダ）にあります:")
            notes.append("https://github.com/ArtifexSoftware/mupdf")
        bodies = [(f.name, f.read_text(encoding="utf-8", errors="replace")) for f in d.files]
        parts.append(section(f"{d.name} {d.version}  ({d.license})", notes, bodies))
    ofl = PKG / "fonts" / "OFL.txt"
    parts.append(section(
        "LTL Evidence Sans（Noto Sans CJK JP のサブセット）",
        ["証拠番号の刻印に使うフォント。"],
        [(ofl.name, ofl.read_text(encoding="utf-8"))]))
    model_files = [MODELS / n for n in ("SOURCE.txt", "MODEL_LICENSES.md", "LICENSE-Apache-2.0.txt")]
    missing = [p.name for p in model_files if not p.is_file()]
    if missing:
        raise SystemExit("OCRのモデルのライセンス文書がありません（tools/fetch_ocr_models.py を先に実行）: "
                         + ", ".join(missing))
    parts.append(section(
        "PaddleOCR PP-OCRv6 small（検出・認識）の ONNX モデル  (Apache-2.0)",
        ["ローカルOCR（テキスト層のないページを読む）に使うモデル。", "https://github.com/PaddlePaddle/PaddleOCR"],
        [(p.name, p.read_text(encoding="utf-8")) for p in model_files]))
    return "".join(parts)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--site", type=Path, default=Path(sysconfig.get_path("purelib")),
                    help="ライブラリが入っている site-packages（既定は実行中の環境）")
    args = ap.parse_args()
    text = build(args.site)
    OUT_DIR.mkdir(exist_ok=True)
    OUT.write_text(text, encoding="utf-8", newline="\n")
    # 本体のライセンス（AGPL v3）もアプリから見られるよう、パッケージにも置く
    (OUT_DIR / "LICENSE.txt").write_text(
        (ROOT / "LICENSE").read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    print(f"書き出しました: {OUT.relative_to(ROOT)}（{len(text):,} 文字）")


if __name__ == "__main__":
    main()
