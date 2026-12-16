"""Decode local or remote frames into memory. Never return raw ffmpeg diagnostics."""

import json
import subprocess

from .core import Failure, check, duration, tool

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
REFERER = "https://www.bilibili.com/"


def run(cmd, timeout):
    try:
        p = subprocess.run(
            cmd,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise Failure("TIMEOUT", "媒体读取超时。请缩小区间或尝试播放器。") from None
    check(p.returncode == 0 and p.stdout, "无法读取该媒体或时间点。", "DECODE")
    return p.stdout


def probe(path, timeout):
    raw = run(
        [
            tool("ffprobe"),
            "-v",
            "error",
            "-protocol_whitelist",
            "file,pipe",
            "-show_entries",
            "stream=index,codec_type,codec_name,duration,width,height:stream_tags=language:format=duration:chapter=start_time,end_time:chapter_tags=title",
            "-of",
            "json",
            str(path),
        ],
        timeout,
    )
    data = json.loads(raw)
    check(data.get("streams"), "未发现视频轨道。", "NO_VIDEO")
    track = next((s for s in data["streams"] if s.get("codec_type") == "video"), None)
    check(track, "未发现视频轨道。", "NO_VIDEO")
    text_streams = [
        s
        for s in data["streams"]
        if s.get("codec_type") == "subtitle"
        and s.get("codec_name") in {"mov_text", "subrip", "webvtt", "ass", "ssa", "text"}
    ]
    text_streams.sort(
        key=lambda s: s.get("tags", {}).get("language", "").lower() not in ("chi", "zho", "zh")
    )
    d = duration(track.get("duration") or data.get("format", {}).get("duration"))
    chapters = [
        {
            "start_ms": int(float(c["start_time"]) * 1000),
            "end_ms": int(float(c["end_time"]) * 1000),
            "title": c.get("tags", {}).get("title", ""),
        }
        for c in data.get("chapters", [])
    ]
    return d, chapters, text_streams[0]["index"] if text_streams else None


def embedded(path, index, timeout):
    data = run(
        [
            tool("ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(path),
            "-map",
            f"0:{index}",
            "-fs",
            "16000000",
            "-f",
            "srt",
            "pipe:1",
        ],
        timeout,
    )
    check(len(data) < 16_000_000, "内嵌字幕过大。")
    return data.decode("utf-8-sig", errors="replace")


def decode(src, start, width, count=1, fps=1.0, timeout=30, roi=(0.0, 0.0, 1.0, 1.0)):
    import cv2
    import numpy as np

    remote = str(src).startswith("http://127.0.0.1:")
    args = [tool("ffmpeg"), "-nostdin", "-v", "error", "-threads", "2"]
    if remote:
        args += [
            "-protocol_whitelist",
            "http,tcp",
            "-rw_timeout",
            "7500000",
            "-user_agent",
            UA,
            "-referer",
            REFERER,
        ]
    else:
        args += ["-protocol_whitelist", "file,pipe"]
    args += ["-ss", f"{start / 1000:.3f}", "-i", str(src), "-map", "0:v:0", "-an", "-sn", "-dn"]
    x, y, r, b = roi
    filters = []
    if count > 1:
        filters.append(f"fps=fps={fps:.8f}:start_time=0:round=up:eof_action=pass")
    if roi != (0.0, 0.0, 1.0, 1.0):
        filters.append(f"crop=iw*{r - x:.9f}:ih*{b - y:.9f}:iw*{x:.9f}:ih*{y:.9f}:exact=1")
    filters.append(
        f"scale='min({width},iw)':'min({width},ih)':force_original_aspect_ratio=decrease"
    )
    args += [
        "-frames:v",
        str(count),
        "-vf",
        ",".join(filters),
        "-fps_mode",
        "passthrough",
        "-f",
        "image2pipe",
        "-c:v",
        "mjpeg",
        "-q:v",
        "2",
        "pipe:1",
    ]
    data = run(args, timeout)
    result = []
    for raw in data.split(b"\xff\xd9"):
        if not raw:
            continue
        arr = cv2.imdecode(np.frombuffer(raw + b"\xff\xd9", np.uint8), cv2.IMREAD_COLOR)
        if arr is not None:
            result.append(arr)
    check(result, "没有可解码的画面。", "DECODE")
    return result


def audio_pcm(src, start, end, timeout):
    "Bounded mono PCM in memory. The source is a local file or the same loopback proxy."
    import numpy as np

    check(0 < end - start <= 63000, "ASR 块长度超限。")
    remote = str(src).startswith("http://127.0.0.1:")
    raw = run(
        [
            tool("ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-protocol_whitelist",
            "http,tcp" if remote else "file,pipe",
            "-ss",
            str(start / 1000),
            "-i",
            str(src),
            "-t",
            str((end - start) / 1000),
            "-map",
            "0:a:0",
            "-vn",
            "-sn",
            "-dn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
        ],
        timeout,
    )
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
