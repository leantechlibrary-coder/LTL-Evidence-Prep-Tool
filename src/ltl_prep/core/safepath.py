"""出力ファイル名・出力先の検証（全機能で共通）。

方針:
  - 元ファイルは変更しない。出力は新しく作ったフォルダへ書く。
  - 既存ファイルは上書きしない（排他作成 'xb' で開く）。
  - 書きかけのファイルを正式な名前で残さない。一時名で書き、書き終えてから正式な名前にする
    （空き容量不足・ネットワークドライブの切断などで途中で失敗すると、一時ファイルは消す）。
  - 出力先が出力フォルダの直下以外を指したら拒否する。
  - Windows で使えない名前（禁止文字・予約名・末尾のピリオド/空白・長すぎる名前）を拒否する。

名前を「直す」のは sanitize_component、「確かめる」のは validate_filename。
外部から来た文字列（証拠説明書の標目、AIの返答など）でファイル名を作るときは、
必ず sanitize_component を通してから safe_output_path で最終確認する。
"""
from __future__ import annotations

import os
import re
import shutil
from contextlib import contextmanager
from pathlib import Path

# Windows のファイル名に使えない文字と制御文字
_FORBIDDEN_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')

# Windows の予約名。拡張子が付いていても予約扱い（CON.pdf も不可）。
# COM/LPT は上付き数字（¹²³）も予約に含まれる。
_RESERVED = {"CON", "PRN", "AUX", "NUL"}
_RESERVED |= {f"COM{c}" for c in "0123456789¹²³"}
_RESERVED |= {f"LPT{c}" for c in "0123456789¹²³"}

# 1要素（ファイル名）の上限。NTFS は UTF-16 で 255 単位。
MAX_COMPONENT_UTF16 = 255
# パス全体の上限。長いパスの設定に頼らず、従来の MAX_PATH（260、終端文字込み）に収める。
MAX_PATH_CHARS = 259


class UnsafePathError(ValueError):
    """出力名・出力先が安全でないときに送出する。メッセージは利用者に見せてよい文言。"""


def _utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def sanitize_component(text: str) -> str:
    """外部由来の文字列を、ファイル名の一部として使える形に整える。

    禁止文字と制御文字を取り除き、前後の空白と末尾のピリオドを落とす。
    予約名や長さの確認はしない（それは validate_filename の役目）。
    """
    s = _FORBIDDEN_RE.sub("", str(text))
    s = s.strip()
    s = s.rstrip(". ")
    return s


def is_reserved_name(name: str) -> bool:
    """Windows の予約名か（拡張子の有無を問わない）。"""
    stem = name.split(".", 1)[0].rstrip(" ")
    return stem.upper() in _RESERVED


def validate_filename(name: str) -> None:
    """ファイル名1要素として安全か確かめる。だめなら UnsafePathError。"""
    if not name or not name.strip():
        raise UnsafePathError("ファイル名が空です。")
    if name in (".", ".."):
        raise UnsafePathError(f"ファイル名として使えません: {name}")
    if _FORBIDDEN_RE.search(name):
        raise UnsafePathError(f"ファイル名に使えない文字が含まれています: {name}")
    if name != name.rstrip(". "):
        raise UnsafePathError(f"ファイル名の末尾にピリオドや空白は使えません: {name}")
    if name != name.lstrip(" "):
        raise UnsafePathError(f"ファイル名の先頭に空白は使えません: {name}")
    if is_reserved_name(name):
        raise UnsafePathError(f"Windows の予約名のため使えません: {name}")
    if _utf16_len(name) > MAX_COMPONENT_UTF16:
        raise UnsafePathError(f"ファイル名が長すぎます（{_utf16_len(name)}文字）: {name[:40]}…")


# 作業フォルダ：PDF分割から続けて進めたときの出力を1か所にまとめる。
#   束.pdf → 束_書証準備/（0_墨消し/ →）1_分割/ → 2_番号付/ → 3_証拠説明書/ → 4_提出用/
# 何も消さず、段階ごとのフォルダはそのまま残す（やり直しがきく）。並ぶフォルダが1つになり、
# 名前を継ぎ足さないのでパスも長くならない。
WORKSPACE_SUFFIX = "_書証準備"
STEP_REDACT = "0_墨消し"
STEP_SPLIT = "1_分割"
STEP_STAMP = "2_番号付"
STEP_SCHEDULE = "3_証拠説明書"
STEP_RENAME = "4_提出用"
OLD_FOLDER = "旧版"   # 作り直した出力の前の版を移す先（作業フォルダの直下）
_STEP_RE = re.compile(r"^[0-4]_")
# 同じ名前の作業フォルダがすでにあると make_unique_dir が _2, _3 … を付けるので、それも作業フォルダとみなす
_WORKSPACE_RE = re.compile(re.escape(WORKSPACE_SUFFIX) + r"(_\d+)?$")


def is_workspace(folder: str | os.PathLike) -> bool:
    """作業フォルダ（…_書証準備、…_書証準備_2 など）か。名前だけで判断する。"""
    return bool(_WORKSPACE_RE.search(Path(folder).name))


def is_step_folder(folder: str | os.PathLike) -> bool:
    """作業フォルダ（…_書証準備）の直下にある段階フォルダ（0_… 〜 4_…）か。"""
    p = Path(folder)
    return bool(_STEP_RE.match(p.name)) and is_workspace(p.parent)


def workspace_of(path: str | os.PathLike) -> Path | None:
    """path を含む作業フォルダ（いちばん近いもの）。なければ None。"""
    for parent in Path(path).resolve().parents:
        if is_workspace(parent):
            return parent
    return None


def make_output_dir(src_folder: str | os.PathLike, suffix: str, step: str | None = None) -> Path:
    """出力用の新しいフォルダを作って返す。

    src_folder が作業フォルダの中の段階フォルダで step が指定されていれば、同じ作業フォルダの
    中に step という名前で作る。それ以外は src_folder の隣に「フォルダ名＋suffix」で作る
    （各画面を単独で使ったとき）。
    既にあれば _2, _3 … と番号を付ける。既存フォルダは使わない（mkdir を exist_ok=False で
    呼ぶので、確認と作成の間に別のものが作られても上書きしない）。
    """
    src = Path(src_folder).resolve()
    if not src.is_dir():
        raise UnsafePathError(f"フォルダが見つかりません: {src}")
    if step and is_step_folder(src):
        return make_unique_dir(src.parent, step)
    return make_unique_dir(src.parent, src.name + suffix)


def make_unique_dir(parent: str | os.PathLike, base: str) -> Path:
    """parent の中に base という名前の新しいフォルダを作って返す。

    既にあれば base_2, base_3 … と番号を付ける。既存フォルダは使わない。
    """
    validate_filename(base)
    parent_p = Path(parent).resolve()
    if not parent_p.is_dir():
        raise UnsafePathError(f"フォルダが見つかりません: {parent_p}")
    for n in range(1, 1000):
        name = base if n == 1 else f"{base}_{n}"
        candidate = parent_p / name
        try:
            candidate.mkdir()
            return candidate
        except FileExistsError:
            continue
    raise UnsafePathError("出力フォルダを作れません（同名のフォルダが多すぎます）。")


def step_dir(work_dir: str | os.PathLike, step: str) -> Path:
    """作業フォルダの中の段階フォルダ（0_墨消し など）。なければ作る。

    証拠一覧が持つ作業フォルダの中だけで使う（同じ作業の2回目以降の出力を同じ段階フォルダに
    版を分けて置くため）。ファイルは versioned_path で新しい名前にするので、上書きはしない。
    """
    work = Path(work_dir).resolve()
    if not work.is_dir() or not is_workspace(work):
        raise UnsafePathError(f"作業フォルダではありません: {work}")
    if not _STEP_RE.match(step):
        raise UnsafePathError(f"段階フォルダの名前が不正です: {step}")
    validate_filename(step)
    d = work / step
    d.mkdir(exist_ok=True)
    if d.is_symlink() or not d.is_dir():
        raise UnsafePathError(f"段階フォルダを作れません: {d}")
    return d


def version_stem(stem: str, version: int) -> str:
    """版の付いた名前。1版目はそのまま、2版目から「_2」「_3」…。"""
    return stem if version <= 1 else f"{stem}_{version}"


def versioned_path(out_dir: str | os.PathLike, stem: str, ext: str = ".pdf") -> Path:
    """out_dir の中の、まだない名前（stem.pdf、stem_2.pdf …）を返す。"""
    for v in range(1, 1000):
        name = version_stem(stem, v) + ext
        if not (Path(out_dir) / name).exists():
            return safe_output_path(out_dir, name)
    raise UnsafePathError("出力ファイルを作れません（同名のファイルが多すぎます）。")


def retire(path: str | os.PathLike, work_dir: str | os.PathLike) -> Path:
    """作業フォルダの中の古い出力（ファイルかフォルダ）を、作業フォルダの「旧版」へ移す。

    消さない・上書きしない。移す先は 旧版/<元の段階フォルダ名>/<名前>（同名があれば _2 …）。
    作業フォルダの外のもの・旧版の中のもの・作業フォルダそのものは移さない（UnsafePathError）。
    戻り値は移した先。
    """
    work = Path(work_dir).resolve()
    src = Path(path)
    if src.is_symlink():
        raise UnsafePathError(f"リンクは移しません: {src}")
    src = src.resolve()
    if not is_workspace(work):
        raise UnsafePathError(f"作業フォルダではありません: {work}")
    try:
        rel = src.relative_to(work)
    except ValueError:
        raise UnsafePathError(f"作業フォルダの外のものは移しません: {src}") from None
    if not rel.parts or rel.parts[0] == OLD_FOLDER:
        raise UnsafePathError(f"移せません: {src}")
    if not src.exists():
        raise UnsafePathError(f"見つかりません: {src}")
    dest_dir = work / OLD_FOLDER / Path(*rel.parts[:-1]) if len(rel.parts) > 1 else work / OLD_FOLDER
    dest_dir.mkdir(parents=True, exist_ok=True)
    stem, ext = (src.stem, src.suffix) if src.is_file() else (src.name, "")
    for v in range(1, 1000):
        dest = dest_dir / (version_stem(stem, v) + ext)
        if dest.exists():
            continue
        if src.is_file():
            _rename_no_replace(src, dest)
        else:
            os.rename(src, dest)   # 直前に無いことを確かめた名前へ
        return dest
    raise UnsafePathError("旧版に移せません（同名が多すぎます）。")


def safe_output_path(out_dir: str | os.PathLike, name: str) -> Path:
    """out_dir 直下の出力先パスを返す。安全でなければ UnsafePathError。

    確かめること: ファイル名として安全か／out_dir の直下を指すか／パスが長すぎないか／
    既に同名のファイルがないか（上書き禁止）。
    """
    validate_filename(name)
    base = Path(out_dir).resolve()
    dest = (base / name).resolve()
    if dest.parent != base:
        raise UnsafePathError(f"出力先が出力フォルダの外を指しています: {name}")
    if len(str(dest)) > MAX_PATH_CHARS:
        raise UnsafePathError(
            f"保存先のパスが長すぎます（{len(str(dest))}文字）。"
            "浅いフォルダで作業するか、標目を短くしてください。"
        )
    if dest.exists():
        raise UnsafePathError(f"同名のファイルが既にあるため書き込みません: {name}")
    return dest


TEMP_PREFIX = ".~"
TEMP_SUFFIX = ".part"


def _temp_path(dest: Path) -> Path:
    """dest と同じフォルダの一時ファイル名（まだ無いもの）。"""
    for i in range(1000):
        tag = "" if i == 0 else f"{i}"
        tmp = dest.with_name(f"{TEMP_PREFIX}{dest.stem}{tag}{TEMP_SUFFIX}")
        if not tmp.exists():
            return tmp
    raise UnsafePathError("一時ファイルを作れません。")


def _rename_no_replace(tmp: Path, dest: Path) -> None:
    """tmp を dest に名前替えする。dest が既にあれば FileExistsError（上書きしない）。"""
    if os.name == "nt":
        os.rename(tmp, dest)          # Windows は既存の名前があれば失敗する
    else:
        os.link(tmp, dest)            # POSIX の rename は上書きするので、link で作ってから消す
        os.unlink(tmp)


@contextmanager
def open_new(dest: Path):
    """新規ファイルとして書く。既に存在すれば FileExistsError（上書きしない）。

    一時名で書き、with を抜けるときに flush・fsync してから正式な名前にする。
    途中で例外が出たら一時ファイルを消し、正式な名前のファイルは作らない。
    """
    dest = Path(dest)
    if dest.exists():
        raise FileExistsError(str(dest))
    tmp = _temp_path(dest)
    f = open(tmp, "xb")
    try:
        try:
            yield f
            f.flush()
            os.fsync(f.fileno())
        finally:
            f.close()
        _rename_no_replace(tmp, dest)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def copy_new(src: str | os.PathLike, dest: Path) -> None:
    """src を dest へ新規作成でコピーする（上書きしない）。更新日時も引き継ぐ。"""
    with open(src, "rb") as fsrc, open_new(dest) as fdst:
        shutil.copyfileobj(fsrc, fdst)
    shutil.copystat(src, dest)


def save_pdf_new(doc, dest: Path, **save_kwargs) -> None:
    """PyMuPDF の Document を dest へ新規作成で保存する（上書きしない）。"""
    data = doc.tobytes(**save_kwargs)
    with open_new(dest) as f:
        f.write(data)
