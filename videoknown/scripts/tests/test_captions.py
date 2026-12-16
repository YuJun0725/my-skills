"""Offline contracts for login checks, subtitle tracks and opt-in transcription."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np
import pytest

from videoknown import core, recognition, tracks, workspace
from videoknown import platform_captions as platform
from videoknown.service import run
from videoknown.subtitles import load


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "DATA", tmp_path)
    monkeypatch.setattr(core, "DATA", tmp_path)
    monkeypatch.setenv("VIDEOKNOWN_NO_BROWSER", "1")
    store = workspace.Store()
    v = core.Resource(
        uid="bilibili:BV1GJ411x7h7:p1",
        source="https://www.bilibili.com/video/BV1GJ411x7h7?p=1",
        title="Fixture",
        platform="bilibili",
        cid=123,
        version="001",
        duration_ms=121000,
        caption_probe="empty",
        caption_state="unavailable",
    )
    store.save(v)
    yield store, v
    store.db.close()


def test_bcc_and_url_validation():
    assert load('{"body":[{"from":0.1,"to":1.23,"content":"电机"}]}', "bcc") == [
        (100, 1230, "电机")
    ]
    for url in [
        "file:///notes",
        "https://127.0.0.1/file",
        "https://bilibili.com.other.invalid/",
        "http://x.hdslb.com/file",
    ]:
        with pytest.raises(core.Failure):
            platform._track_url(url)


def test_player_errors_and_priority(monkeypatch):
    data = {"need_login_subtitle": True, "subtitle": {"subtitles": []}}

    def fetch(url, ctx):
        if "player/wbi" in url:
            return json.dumps({"code": 0, "data": data})
        assert url == "https://aisubtitle.hdslb.com/sample"
        return '{"body":[{"from":0,"to":2,"content":"字幕"}]}'

    monkeypatch.setattr(platform, "_get", fetch)
    assert platform.discover("id", 42)[2] == "login_required"
    data["need_login_subtitle"] = False
    assert platform.discover("id", 42)[2] == "empty"
    data["subtitle"]["subtitles"] = [
        {"lan": "ai-zh", "subtitle_url": "//aisubtitle.hdslb.com/sample"}
    ]
    assert platform.discover("id", 42)[0] == [(0, 2000, "字幕")]
    info = {
        "subtitles": {
            "zh-Hans": [{"data": "1\n00:00:00,000 --> 00:00:02,000\n人工\n\n", "ext": "srt"}]
        }
    }
    assert platform.discover("id", 42, info=info)[0][0][-1] == "人工"
    data["subtitle"]["subtitles"][0]["subtitle_url"] = "https://other.invalid"
    assert platform.discover("id", 42)[2] == "track_failed"
    assert platform.discover("id", 0)[2] == "failed"


def test_session_retry_keeps_native(db, monkeypatch):
    store, v = db
    v.caption_probe = "login_required"
    store.save(v)
    monkeypatch.delenv("VIDEOKNOWN_NO_BROWSER")
    monkeypatch.setattr(tracks, "signed_in", lambda: True)
    monkeypatch.setattr(tracks, "browser_context", lambda: nullcontext("test"))
    monkeypatch.setattr(
        tracks, "discover", lambda *args, **kw: ([(200, 600, "原文")], "bili:auto:ai-zh", "ready")
    )
    assert run("open", v.alias)["captions"] == "ready"
    monkeypatch.setattr(tracks, "discover", lambda *args, **kw: ([], "", "login_required"))
    result = run("captions", v.alias, method="native", browser=True)
    assert result["lines"][0]["text"] == "原文"
    assert result["status"] == "partial"


def test_ocr_and_asr_separate_from_native(db, monkeypatch):
    store, v = db
    v.caption_state = "ready"
    v.caption_source = "bili:auto:ai-zh"
    store.save(v, [(0, 5000, "定位状态")])
    monkeypatch.setattr(
        recognition, "ocr_range", lambda *args: ([[1000, 4000, "订阅状态", 0.97]], 4)
    )
    monkeypatch.setattr(
        recognition, "speech_range", lambda *args: ([[2000, 4000, "语音", 0.7]], "cpu")
    )
    result = run("captions", v.alias, allow_asr=True)
    assert result["track"] == "native" and result["lines"][0]["text"] == "定位状态"
    for method in ("ocr", "asr", "screen"):
        out = run("captions", v.alias, interval="0-6", method=method)
        assert out["stats"]["detected"] == 1
        assert run("captions", v.alias, interval="0-6", method=method)["stats"]["cache_hit"]
    assert run("search", v.alias, query="订阅", method="ocr")["lines"][0]["text"] == "订阅状态"
    assert run("read", v.alias)["lines"][0]["text"] == "定位状态"


def test_default_no_asr(db, monkeypatch):
    _, v = db
    monkeypatch.setattr(recognition, "ocr_range", lambda *args: ([], 12))
    called = []

    def transcribe(*args):
        called.append(args[1:3])
        return [[0, 3000, "语音", 0.8]], "cpu"

    monkeypatch.setattr(recognition, "speech_range", transcribe)
    assert not run("captions", v.alias)["lines"] and not called
    assert run("captions", v.alias, allow_asr=True)["track"] == "asr"
    assert called == [(0, 60000)]


def test_ocr_dedup(monkeypatch):
    monkeypatch.setattr(recognition, "extract_text", lambda img, screen: (img, 0.9))
    samples = [(0, "确认"), (1000, "确认"), (2000, ""), (3000, "确认")]
    rows = recognition.ocr_lines(samples, 1000, 4000)
    assert len(rows) == 2 and rows[0][:2] == [0, 2000]
    assert recognition._speech(np.zeros(16000), "cpu", "zh", (0, 1)) == []


def test_speech_context_words(monkeypatch):
    words = [
        SimpleNamespace(start=i, end=i + 1, word=c, probability=0.8)
        for i, c in enumerate("甲乙丙丁")
    ]
    engine = SimpleNamespace(transcribe=lambda *args, **kw: ([SimpleNamespace(words=words)], None))
    monkeypatch.setattr(recognition, "asr_model", lambda device: engine)
    rows = recognition._speech(np.ones(64000), "cpu", "zh", (1, 3))
    assert rows == [(1, 3, "乙丙", 0.8)]
