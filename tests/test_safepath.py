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
