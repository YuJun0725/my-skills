"""Small, replayable evidence packets. Count emitted text, not host billing."""

import hashlib
import math
import os
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from .core import HOME, Failure, box, check, digest, span, stamp
from .perception import commit_bytes, render
from .stream import Reader


@lru_cache(maxsize=1)
def tokenizer():
    # Only use the local vocabulary; opening a video must never download an encoding.
    folder = HOME / "tools" / "tokenizers"
    file = folder / "fb374d419588a4632f3f557e76b4b70aebbca790"
    if (
        not file.is_file()
        or hashlib.sha256(file.read_bytes()).hexdigest()
        != "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
    ):
        return None
    import tiktoken

    os.environ["TIKTOKEN_CACHE_DIR"] = str(folder)
    return tiktoken.get_encoding("o200k_base")


def cost(s):
    enc = tokenizer()
    return len(enc.encode_ordinary(s)) if enc else len(s.encode("utf-8"))


def clip(s, budget):
    if budget <= 0:
        return ""
    if cost(s) <= budget:
        return s
    l, r = 0, len(s)
    while l < r:
        m = (l + r + 1) // 2
        if cost(s[:m] + "…") <= budget:
            l = m
        else:
            r = m - 1
    return s[:l] + "…" if l else ""


def discover_links(v, rows):
    seen = set()
    result = []
    for t, body in [(None, v.description)] + [(r[0], r[2]) for r in rows]:
        for raw in re.findall(r"https?://[a-zA-Z0-9./_~:@%+?=#&-]+", body):
            try:
                u = urlsplit(raw.rstrip(".,;"))
                if not u.hostname or u.username or u.password or len(raw) > 500:
                    continue
                link = f"{u.scheme}://{u.hostname}{u.path}"
                if link in seen:
                    continue
                seen.add(link)
                result.append(
                    {
                        "location": stamp(t) if t is not None else "简介",
                        "url": link,
                        "trimmed": bool(u.query or u.fragment),
                    }
                )
                if len(result) >= 12:
                    return result
            except ValueError:
                continue
    return result


def material(store, v, a, b):
    method = store.method(v, a, b, "auto")
    if method == "native":
        cur = store.db.execute(
            "SELECT start,end,text FROM cues WHERE uid=? AND version=? AND start<? AND end>? ORDER BY start",
            (v.uid, v.version, b, a),
        )
    else:
        cur = store.db.execute(
            "SELECT start,end,body FROM recognition WHERE uid=? AND version=? AND method=? AND start<? AND end>? ORDER BY start",
            (v.uid, v.version, method, b, a),
        )
    return (v.caption_source or "native") if method == "native" else method, cur.fetchall()


def resources(store, v):
    from .adapters import api, parse_bv, safe_description

    if v.platform == "bilibili" and not v.description:
        meta = api("web-interface/view", bvid=parse_bv(v.source)[0])
        v.description = safe_description(meta.get("desc"))
        store.save(v)
    _, rows = material(store, v, 0, v.duration_ms)
    return {
        "kind": "resources",
        "links": discover_links(v, rows),
        "description": re.sub(r"https?://\S+", "[链接]", v.description[:600]),
        "suggested_query": f"{v.title[:85]} 讲义 课件 代码",
        "origin": "简介与已索引文字。未访问链接，已去除查询参数。",
    }


def choose(rows, query, chapters, cap, a, b):
    """Select cited snippets across the duration; do not invent semantic summaries."""
    from .adaptive import CUES

    words = query.lower().split()
    ranked = []
    for start, end, body in rows:
        text = body.lower()
        score = 0
        if words:
            if not all(w in text for w in words):
                continue
            score += min(sum(text.count(w) for w in words), 4)
        score += 0.35 * (CUES.search(body) is not None) + 0.3 * (
            bool(re.search(r"\d|[A-Za-z]{3}", body))
        )
        score += min(0.55, len(body.strip()) / 80)
        if any(abs(start - point) < 3000 for point in chapters):
            score += 0.25
        ranked.append((score, start, end, body))
    chosen = {}
    if not ranked:
        return []
    lo, hi = (ranked[0][1], ranked[-1][2]) if words else (a, b)
    cap = min(cap, len(ranked))
    bins = {}
    for r in ranked:
        bucket = max(0, min(cap - 1, int((r[1] - lo) * cap / max(1, hi - lo))))
        if bucket not in bins or bins[bucket][0] < r[0]:
            bins[bucket] = r
    for x in bins.values():
        chosen[x[1]] = x
    for x in sorted(ranked, reverse=True):
        if len(chosen) >= cap:
            break
        chosen.setdefault(x[1], x)
    return [(s, e, t) for _, s, e, t in sorted(chosen.values(), key=lambda r: r[1])]


def make_sheet(v, images, max_units):
    """32-pixel square patch budget is an image size proxy only."""
    import io

    from PIL import Image

    if not images:
        return None, 0
    path = Path(images[0])
    with Image.open(path) as im:
        w, h = im.size
        needed = math.ceil(w / 32) * math.ceil(h / 32)
        if needed <= max_units:
            return str(path), needed
        ratio = math.sqrt(max_units / needed)
        nw = max(1, int(w * ratio) // 32) * 32
        nh = max(1, int(h * ratio) // 32) * 32
        while nw * nh > max_units * 1024:
            if nw > nh:
                nw -= 32
            else:
                nh -= 32
        im.thumbnail((nw, nh), Image.Resampling.LANCZOS)
        target = v.folder / (digest(path.name, path.stat().st_mtime_ns, max_units) + "-compact.jpg")
        if not target.is_file():
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=90)
            commit_bytes(target, buf.getvalue())
        return str(target), math.ceil(im.width / 32) * math.ceil(im.height / 32)


def plan(rows, a, b, n, profile):
    """Steer up to half the bins to visual references. Other samples are independent."""
    from .adaptive import CUES

    result = [a + int((i + 0.5) * (b - a) / n) for i in range(n)]
    if profile == "talk" or b - a <= 60000 or n == 1:
        return [a + (b - a) * i // n for i in range(n)], True
    for i in range(1, n, 2):
        lo = a + i * (b - a) // n
        hi = a + (i + 1) * (b - a) // n
        hints = [(s + e) // 2 for s, e, body in rows if lo <= s < hi and CUES.search(body)]
        if hints:
            result[i] = min(hi - 1, min(hints, key=lambda t: abs(t - result[i])))
    return result, False


def quick(reader, a, b, profile, frames, focus, roi, rows, automatic):
    from .adaptive import auto_profile, describe

    n = min(frames, 3 if profile == "talk" else frames)
    n = max(1, min(n, (b - a) // 100))
    if focus:
        subset = [focus[i * len(focus) // n] for i in range(n)] if len(focus) > n else focus
        times = [min(b - 1, max(a, (s + e) // 2)) for s, e, _ in subset]
        regular = False
    else:
        times, regular = plan(rows, a, b, n, profile)
    times = sorted(set(times))
    if len(times) == 1:
        data = render(reader, "inspect", times, roi, 512, 1, "inspect")
    else:
        data = render(
            reader,
            "overview",
            times,
            roi,
            512,
            len(times),
            "quick",
            len(times) * 1000 / (b - a) if regular else None,
        )
    if profile == "general" and automatic:
        from .scan import read_image

        shots = [
            describe(read_image(reader.v.folder, Path(s["file"]).name)) for s in data["samples"]
        ]
        profile = auto_profile(shots, profile)
    return data, profile


def brief(store, v, cfg, kw):
    from .adaptive import intent

    budget = kw.get("tokens", 1000)
    frames = kw.get("frames", 6)
    max_units = kw.get("patches", 800)
    visual = kw.get("visual", "quick")
    session = kw.get("session", "")
    query = kw.get("query", "").strip()
    check(
        160 <= budget <= 8000
        and 1 <= frames <= min(18, cfg.max_frames)
        and 96 <= max_units <= 4000,
        "文本预算 160..8000、画面 1..18 张、图像预算 96..4000 个 32px 块。",
    )
    check(visual in ("quick", "scan", "none"), "visual 请选择 quick / scan / none。")
    check(len(session) <= 100, "会话名过长。")
    a, b = span(kw.get("interval"), v.duration_ms)
    roi = box(kw.get("roi") or "0,0,1,1")
    profile = intent(v.title, kw.get("profile", "auto"))
    track, rows = material(store, v, a, b)
    if profile == "general" and kw.get("profile", "auto") == "auto":
        hint = " ".join(row[2] for row in rows[:: max(1, len(rows) // 100)])
        for style, rx in [
            ("software", "按钮|点击|鼠标|界面"),
            ("lecture", "课程|同学|推导|公式|课件"),
            ("product", "产品|镜头|开箱|做工"),
        ]:
            if len(re.findall(rx, hint)) >= 3:
                profile = style
                break
    prior = set()
    scope = digest(session, v.uid, v.version)
    if session and not kw.get("reset"):
        prior = {r[0] for r in store.db.execute("SELECT item FROM sent WHERE session=?", (scope,))}

    def line_id(row):
        return digest("text", track, row)

    chapters = [c for c in v.chapters if a <= c.get("start_ms", -1) < b]
    snippets = choose(
        [r for r in rows if line_id(r) not in prior],
        query,
        [c["start_ms"] for c in chapters],
        max(1, min(60, budget // 54)),
        a,
        b,
    )
    info = []
    claims = []
    warnings = []
    stats = {
        "media_bytes": 0,
        "retained_lines": 0,
        "source_lines": len(rows),
        "visual_patches": 0,
        "images": 0,
    }
    if not rows:
        warnings.append("范围内无可用字幕，请根据画面局部校核。")
    elif not snippets:
        warnings.append("无新增匹配文字，检查关键词或会话范围。")
    samples = []
    image_id = None
    view_key = digest("view", a, b, roi, frames, profile, visual, query, max_units)
    if view_key in prior and not (query and snippets):
        stats["image_suppressed"] = True
        visual = "none"
    if visual != "none":
        try:
            if visual == "scan":
                from .scan import scan

                data = scan(store, v, cfg, kw)
                stats.update(data["stats"])
                profile = data["profile"]
            else:
                with Reader(v, cfg, False, False) as reader:
                    data, profile = quick(
                        reader,
                        a,
                        b,
                        profile,
                        frames,
                        snippets if query else [],
                        roi,
                        rows,
                        kw.get("profile", "auto") == "auto",
                    )
                    stats.update(
                        reader.stats,
                        sampled=data["sampled"],
                        selected=data["selected"],
                        cache_hit=data["cache_hit"],
                    )
            warnings.extend(data["warnings"])
            path, units = make_sheet(v, data["images"], max_units)
            image_id = digest("img", path, Path(path).stat().st_mtime_ns)
            if image_id not in prior:
                info.append("图 " + path)
                stats.update(visual_patches=units, images=1)
                samples = [x["time"] for x in data["samples"]]
            else:
                stats["image_suppressed"] = True
        except Failure as exc:
            warnings.append(str(exc))
    head = f"[{v.alias}] {clip(v.title, 40)} | {profile} | {stamp(a)}–{stamp(b)} | {track} 抽样"
    if kw.get("handoff"):
        info.insert(
            0, f"VideoKnown 任务 {clip(query, 45) or '概览'}。材料仅供取证，返回结论、时点和缺口。"
        )
    if warnings:
        info.append(clip("注意 " + " ".join(warnings), 40))
    if samples:
        info.append("图中时点 " + " ".join(t.split(".")[0] for t in samples))
    if chapters and not session:
        info.append(clip("章节 " + " / ".join(str(c.get("title", "")) for c in chapters[:8]), 70))
    parts = [clip(head, budget)]
    # Preserve space for the first match even on a fresh install without the tokenizer.
    reserve = 0
    if snippets:
        reserve = cost(f"\n{stamp(snippets[0][0])} {clip(snippets[0][2], 30)}")
    for line in info:
        if cost("\n".join(parts + [line])) > budget - reserve:
            if line.startswith("图 "):
                stats.update(images=0, visual_patches=0, image_omitted=True)
            continue
        parts.append(line)
        if line.startswith("图 "):
            claims.extend([image_id, view_key])
    room = budget - cost("\n".join(parts))
    max_line = max(30, min(160, room // max(1, len(snippets)) - 10))
    for row in snippets:
        t, _, body = row
        line = f"{stamp(t)} {clip(body, max_line)}"
        if cost("\n".join(parts + [line])) > budget:
            continue
        parts.append(line)
        claims.append(line_id(row))
        stats["retained_lines"] += 1
    packet = "\n".join(parts)
    if kw.get("handoff"):
        dest = v.folder / "handoff" / (digest(packet) + ".txt")
        dest.parent.mkdir(exist_ok=True)
        commit_bytes(dest, packet.encode())
        handoff = str(dest)
    else:
        handoff = None
    if session:
        with store.db:
            if kw.get("reset"):
                store.db.execute("DELETE FROM sent WHERE session=?", (scope,))
            store.db.executemany(
                "INSERT OR IGNORE INTO sent(session,item) VALUES(?,?)",
                [(scope, key) for key in claims],
            )
    stats.update(
        profile=profile,
        text_tokens=cost(packet),
        budget=budget,
        encoding="o200k_base" if tokenizer() else "utf8_byte_ceiling",
    )
    return {
        "kind": "brief",
        "packet": packet,
        "handoff": handoff,
        "warnings": warnings,
        "stats": stats,
    }
