"""同梱するライセンス文書が、実際に入る依存と食い違っていないことを確かめる。"""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIC = ROOT / "src" / "ltl_prep" / "licenses"


def _gen():
    spec = importlib.util.spec_from_file_location("gen_thirdparty", ROOT / "tools" / "gen_thirdparty.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["gen_thirdparty"] = mod   # dataclass が自分のモジュールを引けるように
    spec.loader.exec_module(mod)
    return mod


def test_windows_runtime_packages_from_lock():
    pkgs = _gen().windows_runtime_packages()
    # Windows でだけ入るもの・Linux でだけ入るもの・開発用の振り分け
    assert "pywin32-ctypes" in pkgs
    assert not {"secretstorage", "jeepney", "cryptography", "cffi"} & pkgs.keys()
    assert not {"pytest", "ltl-evidence-prep"} & pkgs.keys()
    assert {"onnxruntime", "numpy"} <= pkgs.keys()   # ローカルOCR（packaging は onnxruntime が使う）
    assert {"pymupdf-lite", "pyqt6", "pyqt6-qt6", "pyqt6-sip", "openpyxl", "keyring"} <= pkgs.keys()


def test_thirdparty_list_matches_lock():
    """uv.lock を更新したら tools/gen_thirdparty.py で作り直すこと。"""
    gen = _gen()
    text = (LIC / "THIRDPARTY_LICENSES.txt").read_text(encoding="utf-8")
    header = text.split("=" * 78, 1)[0]
    listed = {}
    for line in header.splitlines():
        if "  ―  " in line and not line.strip().startswith(("Python ", "LTL ", "PaddleOCR ", "（Python に同梱）")):
            name_ver = line.split("  ―  ")[0].split()
            listed[gen.normalize(name_ver[0])] = name_ver[1]
    assert listed == gen.windows_runtime_packages()
    # 各ライブラリに見出しの節がある（本文の有無は生成時に確かめている）
    titles = [t.split("\n", 1)[0] for t in text.split("=" * 78 + "\n")[1::2]]
    for line in header.splitlines():
        if "  ―  " in line and not line.strip().startswith(("Python ", "LTL ", "PaddleOCR ", "（Python に同梱）")):
            name, ver = line.split("  ―  ")[0].split()
            assert any(t.startswith(f"{name} {ver}  (") for t in titles), name
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in text   # PyMuPDF
    assert "SIL OPEN FONT LICENSE" in text.upper()        # 同梱フォント
    assert "PYTHON SOFTWARE FOUNDATION LICENSE" in text.upper()
    assert "PP-OCRv6" in text and "ORT_DISABLE_TELEMETRY" in text   # OCRのモデルと onnxruntime の注記


def test_bundled_license_is_project_license():
    assert (LIC / "LICENSE.txt").read_text(encoding="utf-8") == (ROOT / "LICENSE").read_text(encoding="utf-8")
