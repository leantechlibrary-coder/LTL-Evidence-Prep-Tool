"""exe・MSIX の設定どうしが食い違っていないことを確かめる（Windows がなくても確かめられる部分）。"""

import importlib.util
import struct
import sys
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = ROOT / "packaging"
NS = {
    "f": "http://schemas.microsoft.com/appx/manifest/foundation/windows10",
    "uap": "http://schemas.microsoft.com/appx/manifest/uap/windows10",
    "rescap": "http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities",
}


def _manifest():
    return ET.parse(PKG_DIR / "AppxManifest.xml").getroot()


def _tool(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _png_size(path: Path) -> tuple[int, int]:
    head = path.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n", path
    return struct.unpack(">II", head[16:24])


def test_manifest_executable_matches_spec():
    app = _manifest().find("f:Applications/f:Application", NS)
    assert app.get("Executable") == "ltl-prep.exe"
    assert app.get("EntryPoint") == "Windows.FullTrustApplication"
    assert 'APP = "ltl-prep"' in (PKG_DIR / "ltl-prep.spec").read_text(encoding="utf-8")
    assert '$App   = "ltl-prep"' in (PKG_DIR / "build.ps1").read_text(encoding="utf-8")


def test_manifest_version_is_left_for_build_script():
    """版は build.ps1 が ltl_prep.__version__ から書き込む。手で書かない。"""
    ident = _manifest().find("f:Identity", NS)
    assert ident.get("Version") == "0.0.0.0"
    assert ident.get("ProcessorArchitecture") == "x64"


def test_manifest_continues_evidence_marker_listing():
    """Store の既存の出品「証拠番号付与ツール」の更新として出す（2026-12-08 決定）。

    購入済みの人に更新として届くには、版が番号付与ツール（1.x）より上で、
    Application Id が番号付与ツールと同じ "App" である必要がある。
    """
    import ltl_prep
    major = int(ltl_prep.__version__.split(".")[0])
    assert major >= 2
    app = _manifest().find("f:Applications/f:Application", NS)
    assert app.get("Id") == "App"
    # Partner Center の番号付与ツールの「Product identity」の値（2026-12-08 確認）
    root = _manifest()
    ident = root.find("f:Identity", NS)
    assert ident.get("Name") == "39274LeanTechLibrary.320856D165F97"
    assert ident.get("Publisher") == "CN=E1D73041-BC1A-4C4D-8C9A-825BA5C2CA82"
    assert root.find("f:Properties/f:PublisherDisplayName", NS).text == "LeanTechLibrary"


def test_manifest_capabilities_are_minimal():
    caps = list(_manifest().find("f:Capabilities", NS))
    assert [(c.tag, c.get("Name")) for c in caps] == [(f"{{{NS['rescap']}}}Capability", "runFullTrust")]
    text = (PKG_DIR / "AppxManifest.xml").read_text(encoding="utf-8")
    assert "appExecutionAlias" not in text.replace("（appExecutionAlias）", "")
    assert "Extensions" not in text


def test_manifest_names_match_app_title():
    from ltl_prep.gui.main_window import APP_TITLE
    root = _manifest()
    assert root.find("f:Properties/f:DisplayName", NS).text == APP_TITLE
    ve = root.find("f:Applications/f:Application/uap:VisualElements", NS)
    assert ve.get("DisplayName") == APP_TITLE


def test_manifest_assets_exist_with_right_sizes():
    root = _manifest()
    ve = root.find("f:Applications/f:Application/uap:VisualElements", NS)
    refs = {
        root.find("f:Properties/f:Logo", NS).text: (50, 50),
        ve.get("Square150x150Logo"): (150, 150),
        ve.get("Square44x44Logo"): (44, 44),
        ve.find("uap:DefaultTile", NS).get("Wide310x150Logo"): (310, 150),
    }
    build = (PKG_DIR / "build.ps1").read_text(encoding="utf-8")
    for ref, size in refs.items():
        name = ref.split("\\")[-1]
        assert _png_size(PKG_DIR / "assets" / name) == size, name
        assert f'"{name}"' in build, f"build.ps1 が {name} を MSIX に入れていない"
    ico = (PKG_DIR / "assets" / "app_icon.ico").read_bytes()
    assert ico[:4] == b"\x00\x00\x01\x00"
    count = struct.unpack("<H", ico[4:6])[0]
    widths = sorted(ico[6 + 16 * i] or 256 for i in range(count))   # 0 は 256 の意味
    assert widths == [16, 24, 32, 48, 64, 256]
    for name, size in (("AppTileIcon_300x300.png", (300, 300)), ("AppTileIcon_71x71.png", (71, 71))):
        assert _png_size(PKG_DIR / "assets" / name) == size   # Store の掲載用


def test_versions_agree():
    import ltl_prep
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == ltl_prep.__version__
    assert (ROOT / ".python-version").read_text().strip() == ".".join(map(str, sys.version_info[:3]))


def test_spec_bundles_package_data():
    spec = (PKG_DIR / "ltl-prep.spec").read_text(encoding="utf-8")
    assert '"ltl_prep/fonts"' in spec and '"ltl_prep/licenses"' in spec
    assert "console=False" in spec and "upx=False" in spec


def test_check_bundle_rejects_forbidden_modules():
    cb = _tool("check_bundle")
    toc = "[('ltl_prep.core.split', 'x', 'PYMODULE'), ('pytest', 'y', 'PYMODULE'),\n ('PyQt6.QtNetwork', 'z', 'EXTENSION')]"
    assert cb.forbidden_in_toc(toc) == ["pytest", "PyQt6.QtNetwork"]
    assert cb.forbidden_in_toc("[('testpath', 'x', 'PYMODULE'), ('pipes', 'y', 'PYMODULE')]") == []


def test_check_bundle_classifies_binaries():
    cb = _tool("check_bundle")
    ok = ["_internal/python314.dll", "_internal/_ssl.pyd", "_internal/libcrypto-3-x64.dll",
          "_internal/libffi-8.dll", "_internal/_decimal.pyd", "_internal/VCRUNTIME140_1.dll",
          "_internal/PyQt6/Qt6/bin/Qt6Core.dll", "_internal/_zstd.pyd",
          "_internal/PyQt6/QtWidgets.pyd", "_internal/pymupdf/_mupdf.pyd"]
    for rel in ok:
        assert cb.classify(rel) is None, rel
    ng = ["_internal/_sqlite3.pyd", "_internal/sqlite3.dll", "_internal/tcl86t.dll",
          "_internal/PyQt6/QtNetwork.pyd", "_internal/somepkg.libs/foo.dll", "_internal/unknown.dll",
          "_internal/PyQt6/Qt6/bin/Qt6Network.dll", "_internal/PyQt6/Qt6/bin/opengl32sw.dll",
          "_internal/PyQt6/Qt6/plugins/generic/qtuiotouchplugin.dll"]
    for rel in ng:
        assert cb.classify(rel) is not None, rel


def test_spec_and_checker_drop_the_same_binaries():
    cb = _tool("check_bundle")
    spec = (PKG_DIR / "ltl-prep.spec").read_text(encoding="utf-8")
    for name in cb.FORBIDDEN_BINARIES:
        assert f'"{name}"' in spec, name


def test_every_python_c_lib_has_license_text():
    gen = _tool("gen_thirdparty")
    cb = _tool("check_bundle")
    keys = {k for k, *_ in gen.PYTHON_C_LIBS}
    assert keys == {v for v in cb.PYTHON_BINARIES.values() if v}
    for k in keys | {"zlib-ng"}:   # zlib-ng は Windows 版 Python の zlib（生成時に切り替える）
        text = (ROOT / "tools" / "license_texts" / f"{k}.txt").read_text(encoding="utf-8")
        assert text.startswith("出典: https://github.com/"), k
