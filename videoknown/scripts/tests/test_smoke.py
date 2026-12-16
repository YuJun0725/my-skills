"""Small offline functional checks. No downloads or benchmark suite."""

import subprocess
from contextlib import nullcontext
from pathlib import Path

import pytest

from videoknown import core, stream, workspace
from videoknown.adapters import parse_bv
from videoknown.service import run


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    for mod in (core, stream, workspace):
        monkeypatch.setattr(mod, "DATA", tmp_path / "data")


def test_time_and_public_identity():
    assert core.span("00:01.2-00:02", 3000) == (1200, 2000)
    assert parse_bv("https://www.bilibili.com/video/BV1GJ411x7h7?p=2&x=ignored") == (
        "BV1GJ411x7h7",
        2,
    )
    with pytest.raises(core.Failure):
        parse_bv("https://wrong.invalid/video/BV1GJ411x7h7")
    with pytest.raises(core.Failure):
        core.box("0.9,0,0.2,1")


def test_cleanup(monkeypatch):
    class Input:
        status_code = 200

        def __init__(self):
            self.headers = {}

        def iter_content(self, n):
            yield b"ABC"
            yield b"DEF"

    monkeypatch.setattr(stream, "fetch", lambda url: nullcontext(Input()))
    stats = {"media_bytes": 0}
    with pytest.raises(core.Failure, match="上限"), stream.spool("mock", 5, stats):
        pytest.fail("expected hard limit")
    assert not list((core.DATA / "temp").glob("*.tmp"))
    with stream.spool("mock", 6, stats) as path:
        assert Path(path).read_bytes() == b"ABCDEF"
        with pytest.raises(core.Failure), stream.spool("mock", 10, stats):
            pytest.fail("exclusive access required")
    assert not Path(path).exists()
    with pytest.raises(RuntimeError), stream.spool("mock", 20, stats):
        raise RuntimeError
    assert not list((core.DATA / "temp").glob("*.tmp"))


def test_local(tmp_path):
    source = tmp_path / "样片.mp4"
    subprocess.run(
        [
            core.tool("ffmpeg"),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=duration=3:size=320x180:rate=12",
            "-c:v",
            "mpeg4",
            str(source),
        ],
        check=True,
    )
    srt = source.with_suffix(".srt")
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\n电机 540\n\n", encoding="utf8")
    video = run("open", str(source))
    alias = video["alias"]
    lines = run("search", alias, query="电机", limit=10, offset=0)["lines"]
    assert lines[0]["text"] == "电机 540"
    assert not run("read", alias, interval="0-1", offset=0, limit=4)["lines"]
    params = {"roi": "0,0,1,1", "temporary": False}
    result = run("overview", alias, mode="standard", frames=4, **params)
    assert Path(result["images"][0]).is_file()
    assert run("overview", alias, mode="standard", frames=4, **params)["cache_hit"]
    assert run("watch", alias, interval="0-2", fps=2, **params)["selected"] == 4
    crop = run("inspect", alias, times="0.5,1", width=800, roi="0,0,0.5,0.5", temporary=False)
    assert crop["samples"][0]["size"] == [160, 90]
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\n新的字幕\n\n", encoding="utf8")
    assert run("read", alias, limit=10, offset=0)["lines"][0]["text"] == "新的字幕"
    assert source.is_file()
