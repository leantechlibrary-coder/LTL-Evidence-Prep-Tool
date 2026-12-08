"""PyInstaller で作った exe 一式（dist/ltl-prep）の中身を検査する。build.ps1 から呼ぶ。

確かめること:
  1. 入れない方針のモジュール（テスト用・開発用・tkinter・MCP）が同梱モジュール一覧にない
  2. 刻印フォントとライセンス文書が入っている
  3. 入っている C 拡張・DLL が、第三者ライセンス一覧で扱っているものだけである
     （一覧にない部品＝ライセンス表示の漏れ、なので止める）
  4. Qt の通信・Web 表示・QML の Python モジュール（PyQt6.QtNetwork 等）と、spec で外している
     DLL（Qt6Network.dll 等）を入れていない

使い方:  python tools/check_bundle.py dist/ltl-prep build/ltl-prep/PYZ-00.toc
問題があれば理由を表示して終了コード 1 で終わる。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# 同梱モジュール一覧（PYZ）に入っていてはいけないもの（spec の EXCLUDES と対応）
FORBIDDEN_MODULES = ("tkinter", "_tkinter", "pytest", "_pytest", "pip", "setuptools",
                     "pkg_resources", "PyInstaller", "mcp", "unittest", "test",
                     "PyQt6.QtNetwork", "PyQt6.QtWebEngineCore", "PyQt6.QtWebEngineWidgets",
                     "PyQt6.QtQml", "PyQt6.QtQuick")

REQUIRED_FILES = (
    "_internal/ltl_prep/fonts/LTL-Evidence-Sans.ttf",
    "_internal/ltl_prep/fonts/OFL.txt",
    "_internal/ltl_prep/licenses/LICENSE.txt",
    "_internal/ltl_prep/licenses/THIRDPARTY_LICENSES.txt",
    "_internal/ltl_prep/guide/manual.txt",
    "_internal/ltl_prep/guide/readme.txt",
    "_internal/ltl_prep/models/PP-OCRv6_det_small.onnx",
    "_internal/ltl_prep/models/PP-OCRv6_rec_small.onnx",
    "_internal/ltl_prep/models/MODEL_LICENSES.md",
)

# Python の C 拡張・DLL と、それが含む第三者ライブラリ（gen_thirdparty.PYTHON_C_LIBS のキー）。
# None は第三者ライブラリを含まない（Python 本体の一部）もの。
# ここにないものが入っていたら止める（例：_sqlite3.pyd・tcl86t.dll は一覧にないので止まる）。
PYTHON_BINARIES = {
    r"python3\d*\.dll": None,
    r"_ssl\.pyd": "openssl",
    r"_hashlib\.pyd": "openssl",
    r"libssl-3(-x64)?\.dll": "openssl",
    r"libcrypto-3(-x64)?\.dll": "openssl",
    r"pyexpat\.pyd": "expat",
    r"_elementtree\.pyd": "expat",
    r"_ctypes\.pyd": "libffi",
    r"libffi(-\d+)?\.dll": "libffi",
    r"_bz2\.pyd": "bzip2",
    r"_lzma\.pyd": "xz",
    r"_decimal\.pyd": "mpdecimal",
    r"_zstd\.pyd": "zstd",
    r"zlib\d*\.dll": "zlib",
    r"_zlib\.pyd": "zlib",
    r"(select|unicodedata|_socket|_queue|_multiprocessing|_overlapped|_asyncio|_uuid|_wmi|"
    r"_zoneinfo|_remote_debugging|_zstd|_interpreters|_interpqueues|_interpchannels)\.pyd": None,
    # Microsoft の再頒布可能ランタイム（Python・Qt が使う）
    r"(vcruntime140(_1)?|msvcp140(_1|_2|_atomic_wait|_codecvt_ids)?|concrt140|ucrtbase|api-ms-win-.*)\.dll": None,
}

# 一覧で扱っているパッケージ（これらのフォルダの中の DLL・pyd は各パッケージのライセンスで扱う）
PACKAGE_DIRS = ("PyQt6", "pymupdf", "fontTools", "pywin32_ctypes", "win32ctypes", "ltl_prep",
                "openpyxl", "keyring", "jaraco", "more_itertools", "et_xmlfile",
                # ローカルOCR。numpy.libs は numpy が同梱する OpenBLAS 等（numpy の LICENSE.txt に記載）
                "onnxruntime", "numpy", "numpy.libs", "google", "flatbuffers",
                # Store の試用の確認（pywinrt。_winrt.pyd は winrt-runtime の一部）
                "winrt")

# このアプリは Qt の通信機能を使わない（通信は ai/ の urllib だけ）。PyQt6 の Python モジュール名
FORBIDDEN_QT = ("QtNetwork.", "QtWebEngine", "QtQml.", "QtQuick.")

# spec で外している DLL（入っていたら外し忘れ）。
#   qtuiotouchplugin … ネットワーク越しのタッチ入力（TUIO）。これが Qt6Network を引き込む
#   Qt6Network       … Qt の通信機能
#   opengl32sw       … ソフトウェア OpenGL（Mesa）。QtWidgets の画面には要らない
FORBIDDEN_BINARIES = ("qtuiotouchplugin.dll", "qt6network.dll", "opengl32sw.dll")


def forbidden_in_toc(toc_text: str) -> list[str]:
    found = []
    for m in FORBIDDEN_MODULES:
        if re.search(rf"\('{re.escape(m)}(\.[^']*)?'", toc_text):
            found.append(m)
    return found


def classify(rel: str) -> str | None:
    """dist からの相対パスの DLL・pyd を調べ、問題があれば理由を返す。"""
    parts = rel.replace("\\", "/").split("/")
    name = parts[-1]
    inner = parts[1:-1] if parts[0] == "_internal" else parts[:-1]
    if name.lower() in FORBIDDEN_BINARIES:
        return f"外す方針の DLL が入っています（spec の DROP_BINARIES を確認）: {rel}"
    if name.lower().endswith(".pyd") and name.startswith(FORBIDDEN_QT):
        return f"使わない Qt の通信・QML のモジュールが入っています: {rel}"
    if inner and inner[0] in PACKAGE_DIRS:
        return None
    if inner and inner[0].endswith(".libs") and inner[0] not in PACKAGE_DIRS:        # 一部のホイールが同梱する共有ライブラリ置き場
        return f"一覧で扱っていない同梱ライブラリです: {rel}"
    for pat in PYTHON_BINARIES:
        if re.fullmatch(pat, name, flags=re.IGNORECASE):
            return None
    return f"第三者ライセンス一覧で扱っていない部品です: {rel}"


def check(dist: Path, toc: Path) -> list[str]:
    problems = []
    bad = forbidden_in_toc(toc.read_text(encoding="utf-8", errors="replace"))
    if bad:
        problems.append("入れない方針のモジュールが入っています: " + ", ".join(bad))
    for f in REQUIRED_FILES:
        if not (dist / f).is_file():
            problems.append(f"同梱ファイルがありません: {f}")
    for p in sorted(dist.rglob("*")):
        if p.suffix.lower() in (".dll", ".pyd") and p.is_file():
            rel = p.relative_to(dist).as_posix()
            reason = classify(rel)
            print(("NG  " if reason else "OK  ") + rel)
            if reason:
                problems.append(reason)
    return problems


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    problems = check(Path(sys.argv[1]), Path(sys.argv[2]))
    if problems:
        print("\n検査で問題が見つかりました:")
        for p in problems:
            print("  - " + p)
        return 1
    print("\n検査: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
