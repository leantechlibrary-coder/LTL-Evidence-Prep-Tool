"""証拠一覧（core/evidence_set.py）：一覧だけが証拠を持ち、分割・墨消しは寄り道として戻る。"""
import os
from pathlib import Path

import pytest
from conftest import make_pdf

from ltl_prep.core import evidence_set as es
from ltl_prep.core import redact, safepath, split
from ltl_prep.core.stamp import build_order_plan


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "事件A"
    d.mkdir()
    make_pdf(d / "束.pdf", pages=5, text="bundle")
    make_pdf(d / "契約書.pdf", pages=1, text="contract")
    make_pdf(d / "領収書.pdf", pages=1, text="receipt")
    return d


def _numbers(s: es.EvidenceSet) -> list[str]:
    plan = build_order_plan([{"path": e.current, "branch": e.branch, "rotate": e.rotate}
                             for e in s.entries], "甲")
    return [p["evidence_number"] for p in plan]


def test_add_folder_and_refuse_duplicates(folder, tmp_path):
    s = es.EvidenceSet()
    rep = s.add_folder(str(folder))
    assert len(rep.added) == 3 and not rep.skipped
    # 同じパス（M1）と、別の場所の同じ中身（N2）は断る
    copy = tmp_path / "写し.pdf"
    copy.write_bytes((folder / "契約書.pdf").read_bytes())
    rep2 = s.add_paths([str(folder / "契約書.pdf"), str(copy)])
    assert rep2.added == []
    assert [r for _n, r in rep2.skipped] == ["すでに一覧にあります", "同じ中身のPDFがすでに一覧にあります"]
    assert len(s.entries) == 3


def test_ids_stay_when_reordered(folder):
    s = es.EvidenceSet()
    s.add_folder(str(folder))
    ids = s.ids()
    s.reorder(list(reversed(ids)))
    assert s.ids() == list(reversed(ids))
    s.set_branch([ids[0]], True)   # いまは末尾
    assert s.get(ids[0]).branch
    s.set_branch([s.ids()[0]], True)   # 先頭は枝番にしない
    assert not s.entries[0].branch


def test_lock_blocks_changes_until_unlocked(folder):
    s = es.EvidenceSet()
    s.add_folder(str(folder))
    s.record_stamp(str(folder), {}, {})
    assert s.locked and not s.is_stale()
    with pytest.raises(es.LockedError):
        s.remove([s.ids()[0]])
    with pytest.raises(es.LockedError):
        s.add_paths([str(folder / "束.pdf")])
    s.unlock()
    assert s.is_stale()          # 解除すると、番号付きの出力は古い扱い（N3）
    s.remove([s.ids()[0]])


def test_redact_detour_returns_to_same_position(folder):
    s = es.EvidenceSet()
    s.add_folder(str(folder))
    target = s.entries[1]
    work = s.ensure_work_dir()
    assert work == folder.parent / "事件A_書証準備"
    boxes = [redact.Box(0, 50, 50, 200, 90)]
    res = redact.redact_pdf(target.origin, boxes, work_dir=str(work))
    assert Path(res.output_file).parent == work / safepath.STEP_REDACT
    s.commit_redact(target.id, boxes, res.output_file)
    assert s.entries[1].id == target.id and s.entries[1].state == es.STATE_REDACTED
    assert s.entries[1].origin != s.entries[1].current

    # やり直し：墨消し前のPDFに範囲を足して書き直す。前の出力は旧版へ（H3）
    more = boxes + [redact.Box(0, 50, 120, 200, 160)]
    res2 = redact.redact_pdf(target.origin, more, work_dir=str(work))
    assert Path(res2.output_file).name.endswith("_2.pdf")
    s.commit_redact(target.id, more, res2.output_file)
    assert not Path(res.output_file).exists()
    assert (work / safepath.OLD_FOLDER / safepath.STEP_REDACT / Path(res.output_file).name).exists()
    assert len(s.get(target.id).redact_boxes) == 2


def test_split_detour_replaces_one_entry_and_keeps_others(folder):
    s = es.EvidenceSet()
    s.add_folder(str(folder))     # 束・契約書・領収書（自然順で 契約書, 束, 領収書 の順とは限らない）
    bundle = next(e for e in s.entries if e.name() == "束.pdf")
    others = [e.id for e in s.entries if e.id != bundle.id]
    s.rotate(others[-1])
    at = s.index_of(bundle.id)
    work = s.ensure_work_dir()
    res = split.split_pdf(bundle.current, [2, 4], work_dir=str(work))
    kids = s.commit_split(bundle.id, [2, 4], [str(Path(res.output_dir) / f) for f in res.files], res.ranges)
    assert len(kids) == 3
    assert s.ids()[at:at + 3] == [k.id for k in kids]
    assert all(k.state == es.STATE_SPLIT for k in kids)
    assert s.get(others[-1]).rotate == 90            # ほかの件の回転はそのまま（M2）
    assert bundle.id not in s.ids()


def test_redo_split_keeps_unchanged_pieces(folder):
    s = es.EvidenceSet()
    s.add_paths([str(folder / "束.pdf")])
    work = s.ensure_work_dir()
    b = s.entries[0]
    r1 = split.split_pdf(b.current, [2, 4], work_dir=str(work))
    kids = s.commit_split(b.id, [2, 4], [str(Path(r1.output_dir) / f) for f in r1.files], r1.ranges)
    # 3件目（5ページ目）を墨消し
    last = kids[2]
    res = redact.redact_pdf(last.origin, [redact.Box(0, 50, 50, 200, 90)], work_dir=str(work))
    s.commit_redact(last.id, [redact.Box(0, 50, 50, 200, 90)], res.output_file)
    group = last.split_from.group
    # 区切りを [2, 3, 4] にやり直す：1〜2ページと5ページは変わらない
    new_ranges = split.compute_ranges(5, [2, 3, 4])
    assert s.split_losses(group, new_ranges) == []
    r2 = split.split_pdf(last.split_from.source.current, [2, 3, 4], work_dir=str(work))
    assert r2.files[0] != r1.files[0]   # 名前は版を分ける（上書きしない）
    new = s.commit_split(last.id, [2, 3, 4], [str(Path(r2.output_dir) / f) for f in r2.files],
                         r2.ranges, redo_group=group)
    assert [e.id for e in new][0] == kids[0].id and new[-1].id == last.id
    assert s.get(last.id).redacted                   # 変わらない件の墨消しは残る
    assert len(s.entries) == 4
    # 区切りを変えて5ページ目を含む件が消えるなら、失う墨消しを知らせる（N7）
    losses = s.split_losses(s.get(last.id).split_from.group, split.compute_ranges(5, [2]))
    assert len(losses) == 1 and "墨消し 1か所" in losses[0]


def test_commit_after_entry_removed_is_refused(folder):
    s = es.EvidenceSet()
    s.add_folder(str(folder))
    e = s.entries[0]
    work = s.ensure_work_dir()
    res = redact.redact_pdf(e.origin, [redact.Box(0, 50, 50, 200, 90)], work_dir=str(work))
    s.remove([e.id])
    with pytest.raises(ValueError):
        s.commit_redact(e.id, [], res.output_file)


def test_drafts_listed_and_discarded(folder):
    s = es.EvidenceSet()
    s.add_folder(str(folder))
    rev = s.revision
    s.set_draft(s.ids()[0], es.Draft(es.DRAFT_REDACT, boxes=(redact.Box(0, 1, 1, 50, 50),)))
    assert s.revision == rev                 # 描きかけは出力を変えない
    assert [e.id for e in s.drafts()] == [s.ids()[0]]
    assert "未書き出し 1か所" in s.drafts()[0].draft.describe()
    s.discard_drafts()
    assert not s.has_unsaved()


def test_changed_outside_detects_replacement(folder):
    s = es.EvidenceSet()
    s.add_folder(str(folder))
    e = s.entries[0]
    assert s.changed_outside() == []
    make_pdf(e.current, pages=2, text="swapped")
    os.utime(e.current, ns=(e.seen[1] + 10_000_000, e.seen[1] + 10_000_000))
    assert [x.id for x, _r in s.changed_outside()] == [e.id]


def test_many_pages_and_name_numbers(tmp_path):
    d = tmp_path / "追加"
    d.mkdir()
    make_pdf(d / "甲015.pdf", pages=1)
    make_pdf(d / "束.pdf", pages=es.MANY_PAGES)
    s = es.EvidenceSet()
    s.add_folder(str(d))
    assert [e.name() for e in s.many_pages()] == ["束.pdf"]
    assert {e.name(): e.name_number for e in s.entries} == {"甲015.pdf": "甲015", "束.pdf": ""}


def test_restamp_retires_old_outputs(folder):
    s = es.EvidenceSet()
    s.add_folder(str(folder))
    work = s.ensure_work_dir()
    stamp_dir = safepath.make_unique_dir(work, safepath.STEP_STAMP)
    s.record_stamp(str(stamp_dir), {}, {})
    sched = safepath.make_output_dir(stamp_dir, "_証拠説明書", safepath.STEP_SCHEDULE)
    s.register_output(str(sched))
    s.unlock()
    s.retire_outputs_after_stamp()
    assert not stamp_dir.exists() and not sched.exists()
    old = work / safepath.OLD_FOLDER
    assert (old / safepath.STEP_STAMP).is_dir() and (old / safepath.STEP_SCHEDULE).is_dir()
    assert safepath.make_unique_dir(work, safepath.STEP_STAMP).name == safepath.STEP_STAMP


def test_work_dir_reused_when_loading_previous_workspace(tmp_path):
    step = tmp_path / "束_書証準備_2" / "1_分割"
    step.mkdir(parents=True)
    make_pdf(step / "束_001.pdf")
    s = es.EvidenceSet()
    rep = s.add_folder(str(step))
    assert rep.from_workspace == ["束_001.pdf"]
    assert s.ensure_work_dir() == (tmp_path / "束_書証準備_2").resolve()


def test_numbers_follow_order(folder):
    s = es.EvidenceSet()
    s.add_folder(str(folder))
    assert _numbers(s) == ["甲001", "甲002", "甲003"]


def test_retire_refuses_outside_and_old(tmp_path):
    work = tmp_path / "束_書証準備"
    (work / "0_墨消し").mkdir(parents=True)
    f = work / "0_墨消し" / "a.pdf"
    f.write_bytes(b"x")
    outside = tmp_path / "b.pdf"
    outside.write_bytes(b"y")
    with pytest.raises(safepath.UnsafePathError):
        safepath.retire(outside, work)
    moved = safepath.retire(f, work)
    assert moved == work / "旧版" / "0_墨消し" / "a.pdf"
    with pytest.raises(safepath.UnsafePathError):
        safepath.retire(moved, work)
    # 同じ名前を2回移しても上書きしない
    f.write_bytes(b"z")
    assert safepath.retire(f, work).name == "a_2.pdf"
    assert moved.read_bytes() == b"x"


@pytest.mark.parametrize("name, ok", [("束_書証準備", True), ("束_書証準備_2", True),
                                      ("束_書証準備_x", False), ("束", False)])
def test_is_step_folder_accepts_numbered_workspace(tmp_path, name, ok):
    step = tmp_path / name / "1_分割"
    step.mkdir(parents=True)
    assert safepath.is_step_folder(step) is ok
