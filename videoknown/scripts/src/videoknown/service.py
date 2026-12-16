"""Application entry point. Deliberately independent of the command-line interface."""

import math
import time
from pathlib import Path

from . import adapters
from .core import box, check, config, ms, span, stamp
from .workspace import Store


def resolve(db, source, cfg, refresh=False, subtitle=None):
    cached = db.get(source)
    if cached and not refresh and not subtitle:
        if cached.platform != "local":
            return cached, []
        path = Path(cached.source)
        if not path.is_file():
            return cached, ["原文件已移动，仅可用缓存。"]
        if cached.subtitle_file and Path(cached.subtitle_file).is_file():
            subtitle = cached.subtitle_file
        side = adapters.subtitles.sidecar(path, subtitle)
        if adapters.local_version(path, side) == cached.version:
            return cached, []
    src = cached.source if cached else source
    if src.startswith(("http://", "https://")):
        bv, p = adapters.parse_bv(src)
        known = db.get(f"bilibili:{bv}:p{p}")
        if known and not refresh and not subtitle:
            return known, []
        v, rows, warnings = adapters.bili(src, subtitle)
        if known and v.version == known.version and not rows and known.caption_state == "ready":
            v.caption_state = "ready"
            v.caption_source = known.caption_source
            rows = None
            warnings.append("复用上一次取得的字幕。")
    else:
        v, rows, warnings = adapters.local(src, cfg, subtitle)
    db.save(v, rows)
    return v, warnings


def run(cmd, source, **kw):
    started = time.monotonic()
    cfg = config()
    store = Store()
    try:
        import re

        from . import courses

        if cmd == "usage":
            from .usage import usage

            return dict(status="ok", **usage(store, source, kw["limit"], kw["host"]))
        if cmd in ("course", "index") or (cmd == "search" and re.fullmatch(r"c[0-9]+", source)):
            if cmd == "course":
                data = courses.catalog(store, source, kw)
            elif cmd == "index":
                data = courses.index(store, source, cfg, kw)
            else:
                data = courses.search(store, source, kw["query"], kw, cfg)
            data["status"] = "partial" if data.get("warnings") else "ok"
            data["elapsed_s"] = round(time.monotonic() - started, 3)
            return data
        check(not kw.get("episodes"), "--episodes 只用于课程。")
        source = courses.locate(store, source)
        v, warnings = resolve(
            store,
            source,
            cfg,
            kw.get("refresh", False)
            and (cmd == "open" or kw.get("method", "auto") in ("native", "auto")),
            kw.get("subtitle"),
        )
        from .tracks import HINTS, collect, native_when_possible

        if cmd in ("open", "brief") and v.platform == "bilibili" and v.caption_state != "ready":
            warnings = [w for w in warnings if w not in HINTS.values()]
            warnings.extend(native_when_possible(v, store))
        answer = {
            "caption_probe": v.caption_probe,
            "alias": v.alias,
            "id": v.uid,
            "title": v.title,
            "duration": stamp(v.duration_ms),
            "captions": v.caption_state,
            "caption_source": v.caption_source,
        }
        stats = {}
        if cmd in ("open", "status"):
            answer.update(
                source=v.source,
                version=v.version,
                chapters=v.chapters[:25],
                total_chapters=len(v.chapters),
            )
            if cmd == "status":
                answer.update(store.info(v))
        elif cmd == "brief":
            from .brief import brief

            result = brief(store, v, cfg, kw)
            stats.update(result.pop("stats"))
            warnings.extend(result.pop("warnings"))
            answer.update(result)
        elif cmd == "resources":
            from .brief import resources

            answer.update(resources(store, v))
        elif cmd in ("scan", "slides"):
            from .scan import scan

            result = scan(store, v, cfg, kw, slides=cmd == "slides")
            stats.update(result.pop("stats"))
            warnings.extend(result.pop("warnings"))
            answer.update(result)
        elif cmd in ("read", "search", "captions"):
            collect(store, v, cmd, cfg, kw, answer, stats, warnings)
        else:
            from .perception import render
            from .stream import Reader

            region = box(kw["roi"])
            mode = kw.get("mode", cmd)
            check(mode in ("quick", "standard", "thorough", "inspect", "watch"), "不支持的模式。")
            fps = None
            if cmd == "inspect":
                times = [ms(t.strip()) for t in kw["times"].split(",")]
                check(
                    len(times) <= min(8, cfg.max_frames) and all(t < v.duration_ms for t in times),
                    "最多 8 个有效时间点，且不超过配置上限。",
                )
                width = kw["width"]
                check(160 <= width <= 3840, "width 应在 160..3840。")
                k = len(times)
            else:
                a, b = span(kw.get("interval"), v.duration_ms)
                if cmd == "watch":
                    fps = kw["fps"]
                    check(
                        0.1 <= fps <= 15 and b - a <= 30000,
                        "watch 单次最多 30 秒，fps 应在 0.1..15。",
                    )
                    k = math.ceil((b - a) * fps / 1000)
                    check(
                        k <= cfg.max_frames,
                        f"连续帧超过 {cfg.max_frames} 张，请缩短区间或降低 fps。",
                    )
                    times = [a + int(i * 1000 / fps) for i in range(k)]
                    width = 640
                else:
                    check(
                        mode in ("quick", "standard", "thorough"),
                        "mode 仅支持 quick / standard / thorough。",
                    )
                    k = kw["frames"]
                    check(1 <= k <= min(24, cfg.max_frames), "总览为 1..24 张，并受配置上限约束。")
                    n = max(
                        1, min(k * {"quick": 1, "standard": 3, "thorough": 6}[mode], (b - a) // 100)
                    )
                    times = [a + (b - a) * i // n for i in range(n)]
                    fps = n * 1000 / (b - a)
                    width = 512
            with Reader(v, cfg, cmd == "inspect", kw["temporary"]) as reader:
                data = render(reader, cmd, times, region, width, k, mode, fps)
                warnings.extend(data.pop("warnings"))
                answer.update(data)
                stats.update(
                    reader.stats,
                    sampled=data["sampled"],
                    selected=data["selected"],
                    cache_hit=data["cache_hit"],
                    mode=mode,
                )
        warnings = list(
            dict.fromkeys(
                w
                for w in warnings
                if v.caption_state != "ready" or w not in HINTS.values() or kw.get("browser")
            )
        )
        stats.update(elapsed_s=round(time.monotonic() - started, 3))
        store.log(v, cmd, stats)
        return dict(
            status="partial" if warnings else "ok", warnings=warnings, stats=stats, **answer
        )
    finally:
        store.db.close()
