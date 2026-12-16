"""Shared types, configuration and checked time coordinates."""

import hashlib
import json
import math
import os
import re
import shutil
import tomllib
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, Field


class Failure(Exception):
    def __init__(self, code, hint):
        super().__init__(hint)
        self.code = code


def check(ok, hint, code="INVALID_INPUT"):
    if not ok:
        raise Failure(code, hint)


class Settings(BaseModel, extra="forbid"):
    max_frames: int = Field(30, ge=1, le=60)
    max_chars: int = Field(5000, ge=256, le=20000)
    timeout: int = Field(40, ge=5, le=180)
    temp_bytes: int = Field(1_000_000_000, ge=0, le=1_000_000_000)
    diff: float = Field(8.0, ge=0, le=255)
    cols: int = Field(3, ge=1, le=5)


HOME = Path(os.getenv("VIDEOKNOWN_HOME") or Path(__file__).resolve().parents[3]).resolve()
DATA = HOME / "data"


def config():
    path = DATA / "config.toml"
    return Settings.model_validate(
        tomllib.loads(path.read_text("utf-8-sig")) if path.exists() else {}
    )


def tool(name):
    binary = HOME / "tools" / (name + ".exe" if os.name == "nt" else name)
    found = str(binary) if binary.is_file() else shutil.which(name)
    check(found, f"缺少 {name}，请检查工具目录。", "DEPENDENCY")
    return found


def digest(*args):
    return hashlib.sha256(
        json.dumps(args, ensure_ascii=False, sort_keys=True, default=str).encode()
    ).hexdigest()[:24]


def ms(v):
    check(
        bool(re.fullmatch(r"(?:\d{1,4}:){0,2}\d{1,8}(?:\.\d{1,3})?", v)),
        "时间支持秒、MM:SS 或 HH:MM:SS，可带毫秒。",
    )
    fields = v.split(":")
    check(all(Decimal(s) < 60 for s in fields[1:]), "分与秒字段应小于 60。")
    return sum(int(Decimal(s) * 1000) * 60**i for i, s in enumerate(reversed(fields)))


def stamp(n):
    s, f = divmod(int(n), 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02}:{m:02}:{s:02}.{f:03}"


def span(spec, duration):
    if not spec:
        return (0, duration)
    times = spec.split("-")
    check(len(times) == 2, "--range 应为 起点-终点")
    a, b = map(ms, times)
    check(0 <= a < b <= duration, "时间区间越界或为空。")
    return a, b


def box(spec):
    try:
        x, y, r, b = map(float, spec.split(","))
    except ValueError:
        raise Failure("INVALID_ROI", "ROI 应为左,上,右,下") from None
    check(0 <= x < r <= 1 and 0 <= y < b <= 1, "ROI 需为 0..1 且右下大于左上。")
    return x, y, r, b


class Resource(BaseModel):
    uid: str
    source: str
    platform: str
    title: str
    duration_ms: int = Field(gt=0)
    version: str
    alias: str = ""
    chapters: list[dict] = []
    caption_state: str = "unknown"
    caption_source: str = ""
    caption_probe: str = "unchecked"
    subtitle_file: str = ""
    p: int = 1
    cid: int = 0
    description: str = ""

    @property
    def folder(self):
        path = DATA / "library" / digest(self.uid) / self.version
        path.mkdir(parents=True, exist_ok=True)
        return path


def duration(raw):
    try:
        value = float(raw)
        if math.isfinite(value) and value > 0:
            return max(1, round(value * 1000))
    except (ValueError, TypeError):
        pass
    raise Failure("NO_DURATION", "媒体没有可用时长，暂不支持直播。")
