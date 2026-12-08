import pytest

from ltl_prep.core import safepath as sp


@pytest.mark.parametrize("raw, expected", [
    ('契約\\..\\書:*?"<>|/x', "契約..書x"),
    ("契約\x00書\n\t", "契約書"),
    ("  標目. . ", "標目"),
    ("領収書...", "領収書"),
])
def test_sanitize_component(raw, expected):
    assert sp.sanitize_component(raw) == expected


@pytest.mark.parametrize("name", [
    "CON", "con.pdf", "NUL.txt", "com1.pdf", "LPT9", "COM¹.pdf", "aux .pdf",
])
def test_reserved_names_rejected(name):
    assert sp.is_reserved_name(name)
    with pytest.raises(sp.UnsafePathError):
        sp.validate_filename(name)


@pytest.mark.parametrize("name", [
    "", " ", ".", "..", "a/b.pdf", "a\\b.pdf", "a:b.pdf", "末尾.", "末尾 ", " 先頭.pdf",
    "x" * 256,
])
def test_invalid_names_rejected(name):
    with pytest.raises(sp.UnsafePathError):
        sp.validate_filename(name)


@pytest.mark.parametrize("name", ["甲001 契約書.pdf", "CONTRACT.pdf", "COM10.pdf", "乙A001-1~3 束.pdf"])
def test_valid_names_pass(name):
    sp.validate_filename(name)


def test_make_output_dir_never_reuses(tmp_path):
    src = tmp_path / "事件A"
    src.mkdir()
    d1 = sp.make_output_dir(src, "_提出用")
    d2 = sp.make_output_dir(src, "_提出用")
    assert d1.name == "事件A_提出用" and d2.name == "事件A_提出用_2"
    assert d1.is_dir() and d2.is_dir()


def test_make_output_dir_inside_workspace(tmp_path):
    step1 = tmp_path / "束_書証準備" / "1_分割"
    step1.mkdir(parents=True)
    d1 = sp.make_output_dir(step1, "_番号付", sp.STEP_STAMP)
    d2 = sp.make_output_dir(step1, "_番号付", sp.STEP_STAMP)
    assert d1 == tmp_path / "束_書証準備" / "2_番号付"
    assert d2 == tmp_path / "束_書証準備" / "2_番号付_2"
    # やり直した段階フォルダ（2_番号付_2）から先へ進んでも、同じ作業フォルダの中に作る
    d3 = sp.make_output_dir(d2, "_提出用", sp.STEP_RENAME)
    assert d3 == tmp_path / "束_書証準備" / "4_提出用"


@pytest.mark.parametrize("parent, name", [
    ("事件A", "1_分割"),          # 親が作業フォルダではない
    ("束_書証準備", "分割"),       # 段階フォルダの名前ではない
    ("束_書証準備", "5_その他"),
])
def test_make_output_dir_outside_workspace_uses_suffix(tmp_path, parent, name):
    src = tmp_path / parent / name
    src.mkdir(parents=True)
    d = sp.make_output_dir(src, "_番号付", sp.STEP_STAMP)
    assert d == tmp_path / parent / (name + "_番号付")


def test_safe_output_path_contains_and_refuses_overwrite(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    p = sp.safe_output_path(out, "甲001 契約書.pdf")
    assert p.parent == out.resolve()
    p.write_bytes(b"x")
    with pytest.raises(sp.UnsafePathError):
        sp.safe_output_path(out, "甲001 契約書.pdf")
    with pytest.raises(sp.UnsafePathError):
        sp.safe_output_path(out, "../escape.pdf")


def test_safe_output_path_rejects_long_total_path(tmp_path):
    out = tmp_path / ("深" * 40) / ("層" * 40)
    out.mkdir(parents=True)
    with pytest.raises(sp.UnsafePathError, match="長すぎ"):
        sp.safe_output_path(out, "甲001 " + "あ" * 150 + ".pdf")


def test_copy_new_refuses_existing(tmp_path):
    src = tmp_path / "a.pdf"
    src.write_bytes(b"data")
    dst = tmp_path / "b.pdf"
    sp.copy_new(src, dst)
    assert dst.read_bytes() == b"data"
    with pytest.raises(FileExistsError):
        sp.copy_new(src, dst)


def test_open_new_leaves_nothing_when_write_fails(tmp_path):
    """書き込みの途中で失敗したら、正式な名前のファイルも一時ファイルも残さない（レビュー H2）。"""
    from ltl_prep.core import safepath
    dest = tmp_path / "甲001 契約書.pdf"
    with pytest.raises(OSError):
        with safepath.open_new(dest) as f:
            f.write(b"%PDF-1.7 half")
            raise OSError("No space left on device")
    assert list(tmp_path.iterdir()) == []


def test_open_new_writes_and_refuses_existing(tmp_path):
    from ltl_prep.core import safepath
    dest = tmp_path / "a.pdf"
    with safepath.open_new(dest) as f:
        f.write(b"one")
    assert dest.read_bytes() == b"one"
    assert [p.name for p in tmp_path.iterdir()] == ["a.pdf"]
    with pytest.raises(FileExistsError):
        with safepath.open_new(dest) as f:
            f.write(b"two")
    assert dest.read_bytes() == b"one"
    assert [p.name for p in tmp_path.iterdir()] == ["a.pdf"]
