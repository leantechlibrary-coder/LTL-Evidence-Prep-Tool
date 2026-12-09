"""証拠一覧：証拠番号付与の画面が持つ、証拠の並びと各件の来歴。

証拠を持つのはこの一覧だけにする。分割と墨消しは、一覧の1件を借りて作業し、書き出しが
通ったときだけ結果を元の1件の位置に戻す（寄り道）。画面ごとに入力を別々に持って受け渡すと、
受け渡しのたびに入力を捨てる・古い出力で先へ進む、という事故が起きるため（UI/UX レビュー 2026-12-09）。

  - 各件は変わらない番号（id）を持つ。証拠説明書の行もこの番号で結ぶので、番号を振り直しても
    入力は付いてくる。
  - 番号を付けたら一覧に鍵をかける（locked）。直すときは解除し、解除している間は番号付きの
    出力を古いものとして扱う（証拠説明書・提出用は書き出せない）。
  - 書き出していない描きかけ（墨消しの範囲・分割の区切り）は draft として件に残す。
    番号を付ける前に必ず知らせる。
  - 一覧は保存しない（起動中だけ持つ。Opuさん決定 2026-12-09）。

GUI から独立させ、pytest で確かめる。ファイルは読むだけで、書くのは作業フォルダの中の
「旧版」への移動（retire）だけ。元のPDFには触れない。
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field, replace
from pathlib import Path

from ltl_prep.core import safepath
from ltl_prep.core.redact import Box
from ltl_prep.core.stamp import list_pdfs, parse_mints_number

# ページ数がこれ以上の件は、分割し忘れの束かもしれないので番号を付ける前に1回確かめる（N6）
MANY_PAGES = 20
HASH_CHUNK = 1 << 20

STATE_PLAIN = "元のまま"
STATE_SPLIT = "分割済み"
STATE_REDACTED = "墨消し済み"
STATE_SPLIT_REDACTED = "分割・墨消し済み"

DRAFT_REDACT = "redact"
DRAFT_SPLIT = "split"


class LockedError(RuntimeError):
    """番号を付けた後の一覧は、解除するまで変えられない。"""


@dataclass(frozen=True)
class Draft:
    """書き出していない描きかけ。kind は redact（範囲）か split（区切り）。"""
    kind: str
    boxes: tuple[Box, ...] = ()
    starts: tuple[int, ...] = ()
    group: int | None = None   # 分割のやり直しのときだけ（やり直す分割の番号）

    def count(self) -> int:
        return len(self.boxes) if self.kind == DRAFT_REDACT else len(self.starts)

    def describe(self) -> str:
        if self.kind == DRAFT_REDACT:
            return f"墨消しの途中（未書き出し {len(self.boxes)}か所）"
        return f"分割の途中（未書き出し {len(self.starts)}か所の区切り）"


@dataclass(frozen=True)
class SplitInfo:
    """分割で生まれた件の来歴。source は分割する前の件（やり直しで開き直す）。"""
    group: int
    source: "Entry"
    starts: tuple[int, ...]
    page_range: tuple[int, int]    # source の何ページ目から何ページ目か（0始まり・両端含む）


@dataclass
class Entry:
    id: int
    origin: str            # この件の元のPDF（利用者が入れたもの、または分割の出力）。読むだけ
    current: str           # 今使うPDF（origin か、墨消しの出力）
    pages: int = 0
    branch: bool = False
    rotate: int = 0
    split_from: SplitInfo | None = None
    redact_boxes: tuple[Box, ...] = ()   # 確定した墨消しの範囲（origin の上の座標）
    draft: Draft | None = None
    name_number: str = ""                # ファイル名から読めた号証（甲015 など。M7）
    seen: tuple[int, int] = (0, 0)       # current の大きさと更新日時（外での差し替えを見つける。N1）
    digest: str = ""                     # origin の中身のハッシュ（同じ中身の二重登録を断る。N2）

    @property
    def redacted(self) -> bool:
        return self.current != self.origin

    @property
    def state(self) -> str:
        if self.split_from and self.redacted:
            return STATE_SPLIT_REDACTED
        if self.split_from:
            return STATE_SPLIT
        if self.redacted:
            return STATE_REDACTED
        return STATE_PLAIN

    def name(self) -> str:
        return Path(self.current).name


@dataclass
class AddReport:
    added: list[int] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)   # (ファイル名, 理由)
    from_workspace: list[str] = field(default_factory=list)       # 前回の作業の出力から入れたもの


@dataclass(frozen=True)
class StampRecord:
    """番号付与の結果。revision は付けたときの一覧の版。"""
    revision: int
    output_dir: str
    files: dict[int, str]      # id → 番号付きPDFのパス
    numbers: dict[int, str]    # id → 号証（甲001 など）


def _file_sig(path: str) -> tuple[int, int]:
    st = os.stat(path)
    return st.st_size, st.st_mtime_ns


def file_digest(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(HASH_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _page_count(path: str) -> int:
    from ltl_prep.core.split import inspect_pdf
    return len(inspect_pdf(path))


def _name_number(path: str) -> str:
    m = parse_mints_number(Path(path).name)
    if m is None:
        return ""
    prefix, main, branch = m
    return f"{prefix}{main:03d}" + (f"-{branch}" if branch else "")


class EvidenceSet:
    def __init__(self) -> None:
        self.entries: list[Entry] = []
        self.revision = 0
        self.work_dir: Path | None = None
        self._work_base: Path | None = None   # 作業フォルダを作る場所と名前のもと
        self.locked = False
        self.stamp: StampRecord | None = None
        self.outputs: set[str] = set()        # このアプリが作業フォルダに作ったもの（旧版へ移せるもの）
        self.retire_errors: list[str] = []
        self._next_id = 1
        self._next_group = 1
        self._listeners: list = []

    # --- 通知 ---
    def on_change(self, fn) -> None:
        self._listeners.append(fn)

    def _changed(self, bump: bool = True) -> None:
        if bump:
            self.revision += 1
        for fn in list(self._listeners):
            fn()

    def _check_unlocked(self) -> None:
        if self.locked:
            raise LockedError("番号を付けた後の一覧は変えられません。「番号付与を解除」を押してください。")

    # --- 取り出し ---
    def get(self, entry_id: int) -> Entry | None:
        return next((e for e in self.entries if e.id == entry_id), None)

    def index_of(self, entry_id: int) -> int:
        return next((i for i, e in enumerate(self.entries) if e.id == entry_id), -1)

    def ids(self) -> list[int]:
        return [e.id for e in self.entries]

    def drafts(self) -> list[Entry]:
        return [e for e in self.entries if e.draft is not None and e.draft.count()]

    def many_pages(self) -> list[Entry]:
        return [e for e in self.entries if e.pages >= MANY_PAGES]

    def has_unsaved(self) -> bool:
        return bool(self.drafts())

    def is_stale(self) -> bool:
        """番号付きの出力があるのに、その後で解除した（出力は古い）。"""
        return self.stamp is not None and not self.locked

    def is_current_stamp(self, folder: str) -> bool:
        """folder が今の一覧から付けた番号付きの出力か（鍵がかかっている間だけ）。"""
        return (self.locked and self.stamp is not None and bool(folder)
                and Path(folder).resolve() == Path(self.stamp.output_dir).resolve())

    def is_stamp_dir(self, folder: str) -> bool:
        """folder が、この一覧から付けた番号付きの出力か（今のものでも、解除した後のものでも）。"""
        return (self.stamp is not None and bool(folder)
                and Path(folder).resolve() == Path(self.stamp.output_dir).resolve())

    def is_old_stamp(self, folder: str) -> bool:
        """folder が、解除した後の（古い）番号付きの出力か。"""
        return (self.stamp is not None and not self.locked and bool(folder)
                and Path(folder).resolve() == Path(self.stamp.output_dir).resolve())

    # --- 足す ---
    def add_folder(self, folder: str) -> AddReport:
        """フォルダ直下のPDFを足す。最初に入れたフォルダなら、作業フォルダはその隣（フォルダ名_書証準備）。"""
        pdfs = [str(p) for p in list_pdfs(folder)]
        if not self.entries and self._work_base is None and pdfs:
            f = Path(folder).resolve()
            if safepath.workspace_of(f / "x") is None:
                self._work_base = f
        return self.add_paths(pdfs)

    def add_paths(self, paths: list[str]) -> AddReport:
        """PDFを一覧の末尾に足す。同じパス・同じ中身のPDFは断る（1つの書証に2つの号証を付けない）。"""
        self._check_unlocked()
        rep = AddReport()
        known_paths = {os.path.normcase(str(Path(p).resolve()))
                       for e in self.entries for p in (e.origin, e.current)}
        known_digest = {e.digest for e in self.entries if e.digest}
        for raw in paths:
            p = Path(raw)
            name = p.name
            if not p.is_file() or p.suffix.lower() != ".pdf":
                rep.skipped.append((name, "PDFではありません"))
                continue
            key = os.path.normcase(str(p.resolve()))
            if key in known_paths:
                rep.skipped.append((name, "すでに一覧にあります"))
                continue
            try:
                pages = _page_count(str(p))
                digest = file_digest(str(p))
                sig = _file_sig(str(p))
            except (ValueError, OSError) as exc:
                rep.skipped.append((name, str(exc)))
                continue
            if digest in known_digest:
                rep.skipped.append((name, "同じ中身のPDFがすでに一覧にあります"))
                continue
            if self._work_base is None and not self.entries:
                self._choose_work_base(p)
            if safepath.workspace_of(p) is not None:
                rep.from_workspace.append(name)
            e = Entry(id=self._new_id(), origin=str(p.resolve()), current=str(p.resolve()), pages=pages,
                      name_number=_name_number(str(p)), seen=sig, digest=digest)
            self.entries.append(e)
            known_paths.add(key)
            known_digest.add(digest)
            rep.added.append(e.id)
        if rep.added:
            self._changed()
        return rep

    def _choose_work_base(self, first: Path) -> None:
        """作業フォルダの場所。前回の作業フォルダの中から入れたなら、それをそのまま使う。"""
        ws = safepath.workspace_of(first)
        if ws is not None:
            self.work_dir = ws
        else:   # ファイルから入れたときは、そのファイルの隣に「ファイル名_書証準備」
            self._work_base = first.resolve().parent / (safepath.sanitize_component(first.stem) or "証拠")

    def ensure_work_dir(self) -> Path:
        """作業フォルダ（なければ作る）。一覧ごとに1つ。"""
        if self.work_dir is not None and self.work_dir.is_dir():
            return self.work_dir
        if self._work_base is None:
            raise ValueError("一覧に証拠がありません。")
        base = self._work_base
        self.work_dir = safepath.make_unique_dir(base.parent, base.name + safepath.WORKSPACE_SUFFIX)
        return self.work_dir

    def _new_id(self) -> int:
        i = self._next_id
        self._next_id += 1
        return i

    # --- 並べ替え・枝番・回転・外す ---
    def reorder(self, ids: list[int]) -> None:
        self._check_unlocked()
        if sorted(ids) != sorted(self.ids()):
            raise ValueError("並びが一覧と合いません。")
        if ids == self.ids():
            return
        by_id = {e.id: e for e in self.entries}
        self.entries = [by_id[i] for i in ids]
        if self.entries:
            self.entries[0].branch = False   # 先頭は親がいないので枝番にしない
        self._changed()

    def set_branch(self, ids: list[int], on: bool) -> None:
        self._check_unlocked()
        changed = False
        for i, e in enumerate(self.entries):
            if e.id in ids and not (on and i == 0) and e.branch != on:
                e.branch = on
                changed = True
        if changed:
            self._changed()

    def rotate(self, entry_id: int) -> None:
        self._check_unlocked()
        e = self.get(entry_id)
        if e is not None:
            e.rotate = (e.rotate + 90) % 360
            self._changed()

    def remove(self, ids: list[int]) -> None:
        self._check_unlocked()
        before = len(self.entries)
        self.entries = [e for e in self.entries if e.id not in ids]
        if self.entries:
            self.entries[0].branch = False
        if len(self.entries) != before:
            if not self.entries:
                self._forget_work()
            self._changed()

    def _forget_work(self) -> None:
        """一覧を空にしたら、次に入れる証拠は別の作業として扱う。"""
        self.work_dir = None
        self._work_base = None
        self.stamp = None
        self.outputs.clear()

    # --- 描きかけ ---
    def set_draft(self, entry_id: int, draft: Draft | None) -> None:
        """描きかけを件に残す（出力は変わらないので版は上げない）。"""
        e = self.get(entry_id)
        if e is None:
            return
        if draft is not None and not draft.count():
            draft = None
        if e.draft != draft:
            e.draft = draft
            self._changed(bump=False)

    def discard_drafts(self) -> None:
        if any(e.draft for e in self.entries):
            for e in self.entries:
                e.draft = None
            self._changed(bump=False)

    # --- 外での差し替え ---
    def changed_outside(self) -> list[tuple[Entry, str]]:
        """一覧に入れた後で、外で消された・差し替えられたPDF。"""
        out = []
        for e in self.entries:
            try:
                sig = _file_sig(e.current)
            except OSError:
                out.append((e, "見つかりません"))
                continue
            if sig != e.seen:
                out.append((e, "一覧に入れた後で変わりました"))
        return out

    # --- 寄り道の結果を戻す ---
    def commit_redact(self, entry_id: int, boxes, output_file: str) -> Entry:
        """墨消しの結果を元の1件に入れる。前の墨消しの出力は旧版へ移す。"""
        self._check_unlocked()
        e = self.get(entry_id)
        if e is None:
            raise ValueError("墨消しの途中で、その証拠が一覧から外されました。結果は一覧に入れていません。")
        old = e.current if e.redacted else ""
        e.current = str(Path(output_file).resolve())
        e.redact_boxes = tuple(boxes)
        e.draft = None
        e.seen = _file_sig(e.current)
        self.outputs.add(e.current)
        if old:
            self._retire([old])
        self._changed()
        return e

    def commit_split(self, entry_id: int, starts, files: list[str],
                     ranges: list[tuple[int, int]], redo_group: int | None = None) -> list[Entry]:
        """分割の結果を一覧に入れる。

        redo_group がなければ entry_id の1件を、分けたファイルの件に置き換える。
        redo_group（分割のやり直し）なら、その分割で生まれた件をまとめて置き換える。
        区切りが変わらなかった件は、id・枝番・回転・墨消しをそのまま残す（証拠説明書の入力も付いてくる）。
        """
        self._check_unlocked()
        if len(files) != len(ranges) or not files:
            raise ValueError("分割の結果が不正です。")
        if redo_group is not None:
            members = [e for e in self.entries if e.split_from and e.split_from.group == redo_group]
            if not members:
                raise ValueError("やり直す分割の証拠が一覧にありません。結果は一覧に入れていません。")
            source = members[0].split_from.source
            at = self.index_of(members[0].id)
            old_by_range = {m.split_from.page_range: m for m in members}
            remove_ids = {m.id for m in members}
        else:
            src = self.get(entry_id)
            if src is None:
                raise ValueError("分割の途中で、その証拠が一覧から外されました。結果は一覧に入れていません。")
            source = replace(src, draft=None)
            at = self.index_of(entry_id)
            old_by_range = {}
            remove_ids = {entry_id}
        group = self._next_group
        self._next_group += 1
        st = tuple(sorted(set(int(s) for s in starts)))
        children: list[Entry] = []
        retire: list[str] = []
        for i, (path, rng) in enumerate(zip(files, ranges)):
            path = str(Path(path).resolve())
            info = SplitInfo(group=group, source=source, starts=st, page_range=tuple(rng))
            kept = old_by_range.pop(tuple(rng), None)
            if kept is not None:
                kept.split_from = info   # 同じページの件は残す（新しく書いた同じ中身のファイルは旧版へ）
                kept.draft = None
                children.append(kept)
                retire.append(path)
                self.outputs.add(path)
                continue
            children.append(Entry(
                id=self._new_id(), origin=path, current=path, pages=rng[1] - rng[0] + 1,
                rotate=0, split_from=info,
                name_number="", seen=_file_sig(path), digest=file_digest(path)))
            self.outputs.add(path)
        if redo_group is None:
            # 元の1件の枝番・回転は先頭の件が引き継ぐ（束を回して見ていたなら同じ向き）
            children[0].branch = source.branch
            for c in children:
                c.rotate = source.rotate
        for m in old_by_range.values():   # 消えた件の出力（分割の出力・墨消しの出力）は旧版へ
            retire.extend(p for p in {m.origin, m.current} if p in self.outputs)
        self.entries = [e for e in self.entries if e.id not in remove_ids]
        at = max(0, min(at, len(self.entries)))
        self.entries[at:at] = children
        if self.entries:
            self.entries[0].branch = False
        self._retire(retire)
        self._changed()
        return children

    def split_losses(self, group: int, new_ranges: list[tuple[int, int]]) -> list[str]:
        """分割をやり直すと失うもの（区切りが変わって消える件の墨消し・描きかけ）を件ごとに。"""
        keep = {tuple(r) for r in new_ranges}
        out = []
        for e in self.entries:
            if not (e.split_from and e.split_from.group == group) or e.split_from.page_range in keep:
                continue
            a, b = e.split_from.page_range
            what = []
            if e.redacted:
                what.append(f"墨消し {len(e.redact_boxes)}か所")
            if e.draft:
                what.append(e.draft.describe())
            if what:
                out.append(f"{a + 1}〜{b + 1}ページの証拠（{e.name()}）：" + "・".join(what))
        return out

    # --- 番号付与 ---
    def record_stamp(self, output_dir: str, files: dict[int, str], numbers: dict[int, str]) -> None:
        """全件に番号を付けたら鍵をかける。"""
        self.stamp = StampRecord(self.revision, str(Path(output_dir).resolve()), dict(files), dict(numbers))
        self.outputs.add(self.stamp.output_dir)
        self.locked = True
        self._changed(bump=False)

    def unlock(self) -> None:
        """番号付与を解除する。番号付きの出力は消さず、古い扱いにする。"""
        if self.locked:
            self.locked = False
            self._changed(bump=False)

    def retire_outputs_after_stamp(self) -> None:
        """番号を付け直す前に、前の番号付き出力と、そこから作った説明書・提出用を旧版へ移す。"""
        if self.work_dir is None:
            return
        heads = tuple(s.split("_", 1)[0] + "_" for s in
                      (safepath.STEP_STAMP, safepath.STEP_SCHEDULE, safepath.STEP_RENAME))
        work = self.work_dir.resolve()
        old = [p for p in self.outputs if Path(p).parent == work and Path(p).name.startswith(heads)]
        self._retire(sorted(old))

    def register_output(self, path: str) -> None:
        """証拠説明書・提出用の出力フォルダを覚える（番号を付け直したときに旧版へ移すため）。"""
        p = Path(path).resolve()
        if self.work_dir is not None and p.parent == self.work_dir.resolve():
            self.outputs.add(str(p))

    def _retire(self, paths: list[str]) -> None:
        """古い出力を作業フォルダの旧版へ移す。移せなければ（開いている等）記録して続ける。"""
        self.retire_errors = []
        if self.work_dir is None:
            return
        for p in paths:
            if p not in self.outputs or not Path(p).exists():
                self.outputs.discard(p)
                continue
            try:
                safepath.retire(p, self.work_dir)
            except (OSError, safepath.UnsafePathError) as exc:
                self.retire_errors.append(f"{Path(p).name}：{exc}")
                continue
            self.outputs.discard(p)
