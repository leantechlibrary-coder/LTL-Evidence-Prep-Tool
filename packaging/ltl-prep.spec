# PyInstaller の設定（packaging/build.ps1 から呼ぶ）。
#   uv run --frozen --no-dev --group build pyinstaller --noconfirm packaging/ltl-prep.spec
#
# - onedir（MSIX の中で onefile は不具合を起こす。onefile は起動のたびに一時フォルダへ展開もする）
# - コンソール窓は出さない
# - UPX で圧縮しない（ウイルス対策ソフトの誤検知を招きやすい）
# - 同梱データ（刻印フォント・ライセンス文書）はパッケージ内の位置のまま入れる
#   （stamp.py はパッケージ直下の fonts/ を、about.py は importlib.resources で licenses/ を読む）

from pathlib import Path

ROOT = Path(SPECPATH).parent          # SPECPATH は PyInstaller が渡す（この spec のフォルダ）
PKG = ROOT / "src" / "ltl_prep"
APP = "ltl-prep"                       # AppxManifest.xml の Executable と一致させる

# アプリが使わないのに入りうるもの。入っていないことは build.ps1 でも確かめる
EXCLUDES = [
    "tkinter", "_tkinter", "test", "unittest", "pydoc", "pdb",
    "pytest", "_pytest", "pip", "setuptools", "pkg_resources", "PyInstaller",
    "mcp",
]

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[
        (str(PKG / "fonts"), "ltl_prep/fonts"),
        (str(PKG / "licenses"), "ltl_prep/licenses"),
    ],
    # credentials.py が関数の中で読み込むもの（取りこぼし防止に明示）
    hiddenimports=["keyring.backends.Windows"],
    excludes=EXCLUDES,
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP,
    icon=str(ROOT / "packaging" / "assets" / "app_icon.ico"),
    console=False,
    upx=False,
    debug=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name=APP, upx=False)
