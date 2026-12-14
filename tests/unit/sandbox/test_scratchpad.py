import os

import pytest

from praxis.sandbox.scratchpad import Scratchpad, ScratchpadError


@pytest.fixture
def pad(tmp_path):
    return Scratchpad(tmp_path, "tenant-1", "task-1", max_file_bytes=100, max_total_bytes=250, max_files=3)


def test_roundtrip_and_isolation_between_tasks(tmp_path, pad):
    pad.write("a/b.txt", "hello")
    other = Scratchpad(tmp_path, "tenant-1", "task-2")

    assert pad.read("a/b.txt") == b"hello"
    assert [f.name for f in pad.list()] == ["a/b.txt"]
    assert other.list() == []


@pytest.mark.parametrize(
    "name", ["../escape.txt", "a/../../x", "/etc/passwd", "\\win", "C:/x", "", "a\x00b"]
)
def test_hostile_names_are_refused(pad, name):
    with pytest.raises(ScratchpadError):
        pad.write(name, "x")


@pytest.mark.parametrize("bad", ["..", "a/b", "", "../x", "x y"])
def test_unsafe_task_ids_are_refused(tmp_path, bad):
    with pytest.raises(ScratchpadError):
        Scratchpad(tmp_path, "t", bad)


def test_limits_on_file_size_count_and_total(pad):
    with pytest.raises(ScratchpadError, match="limit"):
        pad.write("big", "x" * 101)
    pad.write("1", "x" * 90)
    pad.write("2", "x" * 90)
    with pytest.raises(ScratchpadError, match="exceed"):
        pad.write("3", "x" * 90)  # 270 > 250 total
    pad.write("2", "y")  # overwriting is measured as a replacement, not an add
    pad.write("3", "z")
    with pytest.raises(ScratchpadError, match="holds"):
        pad.write("4", "w")


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_a_symlink_planted_by_sandboxed_code_cannot_leak_host_files(tmp_path, pad):
    secret = tmp_path / "host_secret.txt"
    secret.write_text("TOP SECRET")
    pad.ensure()
    (pad.path / "innocent.txt").symlink_to(secret)  # what hostile code could do

    assert pad.list() == []  # not listed
    with pytest.raises(ScratchpadError):
        pad.read("innocent.txt")  # and not readable


def test_clear_removes_everything(pad):
    pad.write("a", "x")
    pad.clear()
    assert pad.list() == [] and not pad.path.exists()
