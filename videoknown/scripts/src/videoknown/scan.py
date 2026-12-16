"""Scan one bounded, low-resolution window at a time, independently of output size."""

import json
from collections import Counter

import cv2
import numpy as np

from . import adaptive
from .core import Failure, box, check, digest, span, stamp
from .perception import commit_bytes, grid, save
from .stream import Reader

REV = "adaptive-4"


def read_image(root, filename):
    path = root / filename
    check(path.parent.resolve() == root.resolve() and not path.is_symlink(), "非法图片路径。")
    img = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    check(img is not None, "图片缓存不可读，请用 --refresh。", "CACHE")
    return img


def window(reader, root, lo, hi, step, roi, requested, base, slides, refresh, text_changes=False):
    name = digest(REV, lo, hi, step, roi, requested, base, slides, text_changes)
    manifest = root / (name + ".json")
    if manifest.exists() and not refresh:
        data = json.loads(manifest.read_text(encoding="utf8"))
        if all((root / x["file"]).is_file() for x in data["items"]):
            return data, True
    n = max(1, (hi - lo + step - 1) // step)
    batch = reader.get(lo, 512 if slides else 384, n, 1000 / step, roi)
    frames = [(lo + step * i, img) for i, img in enumerate(batch)]
    rows, profile, cap = adaptive.candidates(frames, requested, base, slides)
    if text_changes:
        from .recognition import extract_text

        prev = ""
        for row in rows:
            body, conf = extract_text(row["image"], screen=True)
            norm = "".join(body.casefold().split())
            if norm and conf >= 0.75:
                if prev and norm != prev:
                    row["reason"] = "text"
                    row["score"] += 0.28
                row["text_key"] = digest(norm)
                row["ocr"] = body[:500]
                prev = norm
    for row in rows:
        # Include spatial detail in the duplicate check for local UI changes.
        small = cv2.resize(row["image"], (96, 54), interpolation=cv2.INTER_AREA)
        row["signature"] = digest((small // 32).tobytes().hex())
    unique = adaptive.deduplicate(rows)
    selected = adaptive.shortlist(unique, cap if not slides else max(cap, 24), lo, hi)
    for i, row in enumerate(selected):
        row["file"] = f"{name}-{i:03}-{row['signature']}.jpg"
        save(root / row["file"], row.pop("image"))
    data = {
        "start": lo,
        "end": hi,
        "sampled": len(frames),
        "requested": n,
        "events": len(rows),
        "retained": len(selected),
        "profile": profile,
        "items": selected,
    }
    if len(frames) >= n:
        commit_bytes(manifest, json.dumps(data, ensure_ascii=False).encode())
    return data, False


def scan(store, v, cfg, params, slides=False):
    a, b = span(params.get("interval"), v.duration_ms)
    requested = params.get("profile", "auto")
    base = adaptive.intent(v.title, requested)
    if slides and requested == "auto":
        base = "lecture"
    roi = box(params.get("roi") or "0,0,1,1")
    rate = params.get("fps") or (2 if base in ("motion", "software") else 1)
    check(0.2 <= rate <= 4, "扫描频率范围是 0.2..4 fps。")
    step = round(1000 / rate)
    count, offset = params.get("frames", 9), params.get("offset", 0)
    check(1 <= count <= min(24, cfg.max_frames) and offset >= 0, "单页 1..24 张且不超过配置上限。")
    root = v.folder / "scans"
    root.mkdir(exist_ok=True)
    rows = []
    profiles = Counter()
    total = events = reused = chunks = 0
    warnings = []
    with Reader(v, cfg, False, False) as reader:
        # No more than 90 frames held at a time. Completed windows are restartable.
        length = max(1, min(90, 60000 // step)) * step
        for lo in range(a, b, length):
            hi = min(lo + length, b)
            try:
                data, hit = window(
                    reader,
                    root,
                    lo,
                    hi,
                    step,
                    roi,
                    requested,
                    base,
                    slides,
                    params.get("refresh"),
                    params.get("text_changes", False),
                )
            except Failure as err:
                if not rows:
                    raise
                warnings.append(f"{stamp(lo)} 之后未完成，{err} 重试相同命令可复用已完成区间。")
                break
            profiles[data["profile"]] += 1
            reused += int(hit)
            chunks += 1
            total += data["sampled"]
            events += data["events"]
            if data["sampled"] < data["requested"]:
                warnings.append(
                    f"{stamp(lo)} 附近仅取得 {data['sampled']}/{data['requested']} 帧。"
                )
            rows.extend(data["items"])
    unique = adaptive.deduplicate(rows)
    check(unique, "暂无可用画面。", "NO_VIDEO")
    if slides:
        show = unique[offset : offset + count]
        check(show, "没有更多页面。")
    else:
        show = adaptive.shortlist(unique, count, a, b)
    idx = digest(
        REV,
        v.version,
        a,
        b,
        roi,
        requested,
        base,
        step,
        slides,
        params.get("text_changes", False),
        len(rows),
        total,
    )
    manifest = root / (idx + "-index.json")
    meta = {
        "source": v.uid,
        "version": v.version,
        "start": a,
        "end": b,
        "step_ms": step,
        "roi": roi,
        "warnings": warnings,
        "items": unique,
    }
    # The standalone index contains the timeline and caption pointers for every
    # retained candidate, even if this CLI request only renders the first page.
    for record in unique:
        t = record["t"]
        method = store.method(v, t, t + 1, "auto")
        cues, _ = store.lines(v, t, t + 1, "", 0, 1, 100, method)
        record["caption"] = cues[0]["text"] if cues else ""
        record["track"] = method
    commit_bytes(manifest, json.dumps(meta, ensure_ascii=False, indent=1).encode())
    page = root / (digest(idx, [r["file"] for r in show], cfg.cols) + "-sheet.jpg")
    if params.get("refresh") or not page.exists() or reused != chunks:
        grid([(r["t"], read_image(root, r["file"])) for r in show], page, cfg.cols)
    samples = []
    for record in show:
        t = record["t"]
        # Join the source timeline, not subtitles from a different asset or version.
        x, y, r, bottom = roi
        region = record["roi"]
        change = [
            round(origin + value * scale, 4)
            for origin, value, scale in zip(
                (x, y, x, y), region, (r - x, bottom - y, r - x, bottom - y)
            )
        ]
        entry = {
            "time": stamp(t),
            "file": str(root / record["file"]),
            "reason": record["reason"],
            "profile": record["profile"],
            "delta": record["change"],
            "change_roi": change,
            "caption": record["caption"],
            "track": record["track"],
        }
        if "ocr" in record:
            entry["ocr"] = record["ocr"][:180]
        elif params.get("ocr"):
            from .recognition import extract_text

            evidence = root / (record["file"] + ".ocr.json")
            if not evidence.exists() or params.get("refresh"):
                body, score = extract_text(read_image(root, record["file"]), screen=True)
                commit_bytes(
                    evidence,
                    json.dumps({"text": body, "score": score}, ensure_ascii=False).encode(),
                )
            entry["ocr"] = json.loads(evidence.read_text("utf8"))["text"][:180]
        samples.append(entry)
    stats = dict(
        **reader.stats,
        sampled=total,
        events=events,
        selected=len(show),
        unique=len(unique),
        cache_hit=bool(chunks and reused == chunks),
        cached_windows=reused,
        windows=chunks,
        profile=profiles.most_common(1)[0][0],
    )
    return dict(
        kind="slides" if slides else "scan",
        samples=samples,
        manifest=str(manifest),
        scope=[stamp(a), stamp(b)],
        step_ms=step,
        profiles=dict(profiles),
        images=[str(page)],
        next_offset=offset + len(show) if slides and offset + len(show) < len(unique) else None,
        changes=[
            {"time": s["time"], "roi": s["change_roi"]}
            for s in sorted(samples, key=lambda s: -s["delta"])
            if s["reason"] != "start"
        ][:3],
        **stats,
        stats=stats,
        warnings=warnings,
    )
