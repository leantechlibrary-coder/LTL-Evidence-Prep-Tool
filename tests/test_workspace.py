"""分割から提出用まで続けて進めたとき、出力が1つの作業フォルダにまとまること。"""
from pathlib import Path

from conftest import make_pdf

from ltl_prep.core import rename, safepath, schedule, split
from ltl_prep.core import rename_input as RI
from ltl_prep.core.stamp import build_order_plan, execute_stamps, list_pdfs


def test_full_flow_stays_in_one_workspace(tmp_path):
    src = tmp_path / "束.pdf"
    make_pdf(src, pages=3, text="p")
    before = src.read_bytes()

    res = split.split_pdf(str(src), [1, 2])
    work = tmp_path / "束_書証準備"
    assert Path(res.output_dir) == work / "1_分割"

    entries = [{"path": p} for p in list_pdfs(res.output_dir)]
    stamped = execute_stamps(build_order_plan(entries, "甲"), res.output_dir)
    assert stamped["failed"] == []
    assert Path(stamped["output_dir"]) == work / "2_番号付"

    items = schedule.collect_items(stamped["output_dir"])
    xlsx = schedule.write_schedule_xlsx(
        items, safepath.make_output_dir(stamped["output_dir"], "_証拠説明書", safepath.STEP_SCHEDULE))
    assert Path(xlsx).parent == work / "3_証拠説明書"

    plans = rename.build_plan(stamped["output_dir"], RI.parse_pasted("甲1\t契約書\n甲2\t請求書\n甲3\t領収書\n"))
    results, out_dir = rename.execute(plans, stamped["output_dir"])
    assert all(ok for _, ok, _ in results)
    assert Path(out_dir) == work / "4_提出用"

    # 元の場所に増えたのは作業フォルダ1つだけ。元PDFはそのまま
    assert sorted(p.name for p in tmp_path.iterdir()) == ["束.pdf", "束_書証準備"]
    assert sorted(p.name for p in work.iterdir()) == ["1_分割", "2_番号付", "3_証拠説明書", "4_提出用"]
    assert src.read_bytes() == before
