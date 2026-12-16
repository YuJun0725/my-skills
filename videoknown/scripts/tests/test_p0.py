"""Deterministic P0 tests. No account, network or large models."""

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest

from videoknown import (
    adapters,
    adaptive,
    brief,
    core,
    courses,
    platform_captions,
    tracks,
    workspace,
)
from videoknown.service import run
from videoknown.usage import totals


@pytest.fixture
def store(tmp_path, monkeypatch):
    for m in (core, workspace):
        monkeypatch.setattr(m, "DATA", tmp_path)
    monkeypatch.setattr(tracks, "signed_in", lambda: False)
    s = workspace.Store()
    yield s
    s.db.close()


def synthetic(dest):
    # A one-second contrasting inset at 7-8s between the 0,4,8s uniform samples.
    subprocess.run(
        [
            core.tool("ffmpeg"),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=gray:s=640x360:d=12:r=10",
            "-vf",
            "drawbox=x=80:y=60:w=450:h=220:c=white:t=fill:enable='gte(t,7)*lt(t,8)',drawbox=x=100:y=90:w=250:h=40:c=blue:t=fill:enable='gte(t,7)*lt(t,8)'",
            "-c:v",
            "mpeg4",
            str(dest),
        ],
        check=True,
    )
    dest.with_suffix(".srt").write_text(
        "1\n00:00:07,000 --> 00:00:08,000\n电机参数 42\n\n", encoding="utf8"
    )


def test_short_insert(store, tmp_path):
    p = tmp_path / "实验课程.mp4"
    synthetic(p)
    v = run("open", str(p))["alias"]
    data = run("scan", v, frames=3, fps=2)
    assert data["sampled"] == 24
    assert data["selected"] == 2
    assert any(s["caption"] == "电机参数 42" for s in data["samples"])
    assert run("scan", v, frames=2, fps=2)["cache_hit"]
    x = run("slides", v, frames=1)
    assert x["next_offset"] == 1
    page = run("slides", v, frames=1, offset=1)
    assert page["cache_hit"] and page["next_offset"] is None
    assert page["samples"][0]["caption"] == "电机参数 42"


def test_local_patch():
    pic = np.full((108, 192, 3), 240, np.uint8)
    changed = pic.copy()
    changed[40:47, 101:112] = 0
    rows, _, _ = adaptive.candidates(
        [(0, pic), (500, changed), (1000, changed)], "software", "software"
    )
    assert any(r["reason"] == "region" for r in rows)
    assert adaptive.intent("给用户的安装教程", "auto") == "software"
    assert adaptive.intent("每周课程", "auto") == "lecture"
    assert adaptive.intent("每周课程", "motion") == "motion"


def test_collection(store, monkeypatch):
    meta = {
        "title": "合集",
        "pages": [
            {"page": 1, "cid": 8, "duration": 9, "part": "片头"},
            {"page": 2, "cid": 9, "duration": 11, "part": "第二节"},
        ],
    }
    monkeypatch.setattr(adapters, "api", lambda *a, **k: meta)
    monkeypatch.setattr(adapters, "stream_urls", lambda *a, **k: pytest.fail("media"))
    monkeypatch.setattr(adapters, "ytdlp", lambda *a, **k: pytest.fail("unneeded ytdlp"))
    monkeypatch.setattr(
        platform_captions,
        "discover",
        lambda bv, cid, ctx: ([(0, 1200, "深度"), (1300, 2600, "学习" + str(cid))], "zh", "ready"),
    )
    key = run("course", "https://www.bilibili.com/video/BV1GJ411x7h7/")["alias"]
    assert run("index", key, limit=1)["pending"] == 1
    assert run("index", key)["ready"] == 2
    assert run("index", key)["processed"] == 0
    assert run("course", key, mark="2", state="done")["done"] == 1
    assert run("course", "https://www.bilibili.com/video/BV1GJ411x7h7/")["done"] == 1
    assert run("search", key, query="深度学习", episodes="2")["items"][0]["ref"] == key + "/2"
    assert run("search", key, query="学习", limit=1)["next_offset"] == 1
    assert run("read", key + "/2")["lines"][1]["text"] == "学习9"
    assert run("index", key, full=True)["media_bytes"] == 0


def test_season():
    meta = {
        "ugc_season": {
            "title": "A",
            "id": 5,
            "sections": [
                {
                    "title": "B",
                    "episodes": [
                        {
                            "title": "C",
                            "bvid": "BV1GJ411x7h7",
                            "cid": 46,
                            "page": {"duration": 34, "page": 2},
                        }
                    ],
                }
            ],
        }
    }
    ident, title, kind, rows, n = courses.parse_meta(meta, "BV1GJ411x7h7")
    assert (ident, title, kind, n) == ("season:5", "A", "season", 1)
    assert rows[0]["source"].endswith("?p=2") and rows[0]["section"] == "B"


def test_brief_separate_session(store, tmp_path):
    p = tmp_path / "课程样片.mp4"
    synthetic(p)
    a = run("open", str(p))["alias"]
    k = run("course", a, kind="list")["alias"]
    params = {"query": "电机", "tokens": 350, "frames": 3, "session": "t1", "patches": 120}
    first = run("brief", k + "/1", **params)
    assert first["stats"]["text_tokens"] == brief.cost(first["packet"]) <= 350
    assert 0 < first["stats"]["visual_patches"] <= 120
    assert "电机参数" in first["packet"]
    second = run("brief", a, **params)
    assert second["stats"]["images"] == 0 and second["stats"]["retained_lines"] == 0
    second = run("brief", a, reset=True, handoff=True, **params)
    assert "电机参数" in Path(second["handoff"]).read_text("utf8")
    smaller = run("brief", a, visual="none", tokens=160)
    assert smaller["stats"]["text_tokens"] <= 160
    with pytest.raises(core.Failure):
        run("brief", a, tokens=12)


def test_links_and_meter(tmp_path):
    v = core.Resource(
        uid="x",
        platform="local",
        source="test",
        title="T",
        duration_ms=1,
        version="1",
        description="https://example.com/lect?key=hidden",
    )
    assert brief.discover_links(v, [])[0]["url"] == "https://example.com/lect"
    assert "hidden" not in adapters.safe_description(v.description)
    log = tmp_path / "meter.jsonl"
    tokens = {
        "type": "token_count",
        "info": {
            "total_token_usage": {"input_tokens": 99, "cached_input_tokens": 50, "output_tokens": 7}
        },
    }
    with log.open("w", encoding="utf8") as f:
        for p in [{"type": "task_started"}, tokens, tokens, {"type": "task_complete"}]:
            print(json.dumps({"timestamp": "time", "type": "event_msg", "payload": p}), file=f)
    assert totals(log)[0]["uncached_plus_output"] == 56


def test_sampling_guided_and_blind():
    rows = [(35_000, 37_000, "现在看这里的图表"), (62_000, 64_000, "看这个参数")]
    anchors, regular = brief.plan(rows, 0, 120000, 4, "software")
    assert not regular
    assert anchors[1] == 36000 and anchors[2] == 75000
    assert brief.plan(rows, 0, 120000, 3, "talk") == ([0, 40000, 80000], True)


def test_directory_and_saved_progress(store, tmp_path):
    video = tmp_path / "第10集.mp4"
    synthetic(video)
    import shutil

    other = tmp_path / "第2集.mp4"
    shutil.copyfile(video, other)
    key = run("course", str(tmp_path))["alias"]
    assert run("course", key)["items"][0]["title"] == "第2集"
    assert run("index", key, limit=1)["pending"] == 1
    assert run("index", key, limit=1)["ready"] == 1
    assert run("search", key, query="电机")["items"][0]["ref"] == key + "/2"
    assert run("course", key, mark="1-2", state="done")["done"] == 2
    assert run("course", str(tmp_path))["done"] == 2


def test_page_ocr_and_resume(store, tmp_path, monkeypatch):
    from videoknown import recognition

    path = tmp_path / "lecture.mp4"
    synthetic(path)
    v = run("open", str(path))
    calls = []

    def ocr(im, screen):
        calls.append(im.shape)
        return "白色" if im.mean() > 140 else "灰色", 0.99

    monkeypatch.setattr(recognition, "extract_text", ocr)
    out = run("slides", v["alias"], frames=1, text_changes=True)
    first = len(calls)
    assert first >= 2 and out["samples"][0]["ocr"]
    run("slides", v["alias"], frames=1, offset=1, text_changes=True)
    assert len(calls) == first
    data = json.loads(Path(out["manifest"]).read_text(encoding="utf8"))
    assert any("电机" in x["caption"] for x in data["items"])


def test_brief_when_no_vocabulary(store, tmp_path, monkeypatch):
    f = tmp_path / "本地.mp4"
    synthetic(f)
    monkeypatch.setattr(brief, "tokenizer", lambda: None)
    d = run("brief", str(f), tokens=160, visual="none")
    assert d["stats"]["encoding"] == "utf8_byte_ceiling"
    assert len(d["packet"].encode()) <= 160
