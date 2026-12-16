"""Catalogue-only discovery. The indexing path never resolves audio or video streams."""

import re
import time
from contextlib import ExitStack
from pathlib import Path

from . import adapters, platform_captions, tracks
from .core import Failure, Resource, check, digest, stamp


def number(key):
    check(re.fullmatch(r"c[1-9]\d{0,9}", key), "课程编号应为 c1 等。")
    return int(key[1:])


def course_info(store, key):
    row = store.db.execute("SELECT title,kind FROM courses WHERE id=?", (number(key),)).fetchone()
    check(row, "课程不存在，请先用 course 登记。", "NOT_FOUND")
    return row


def entries(store, key):
    course_info(store, key)
    cur = store.db.execute("SELECT * FROM lessons WHERE course=? ORDER BY pos", (number(key),))
    cols = [a[0] for a in cur.description]
    return [dict(zip(cols, r)) for r in cur]


def locate(store, key):
    match = re.fullmatch(r"(c[1-9]\d{0,9})/([1-9]\d{0,9})", key)
    if not match:
        return key
    item = store.db.execute(
        "SELECT uid,source,cid FROM lessons WHERE course=? AND pos=?",
        (number(match[1]), int(match[2])),
    ).fetchone()
    check(item, "课程中没有该集。", "NOT_FOUND")
    v = store.get(item[0])
    return v.alias if v and (not v.cid or not item[2] or v.cid == item[2]) else item[1]


def positions(text, count):
    if not text:
        return set(range(1, count + 1))
    chosen = set()
    for seg in text.split(","):
        check(re.fullmatch(r"\d{1,8}(-\d{1,8})?", seg), "集数使用 1-3,5 格式。")
        pair = list(map(int, seg.split("-")))
        check(1 <= pair[0] <= pair[-1] <= count, "集数超出目录。")
        chosen.update(range(pair[0], pair[-1] + 1))
    return chosen


def item(bv, p, cid, title, seconds, section=""):
    check(re.fullmatch("BV[A-Za-z0-9]{10}", bv) and 1 <= p <= 99999, "无效的分 P 标识。")
    return {
        "uid": f"bilibili:{bv}:p{p}",
        "title": title or bv,
        "source": f"https://www.bilibili.com/video/{bv}?p={p}",
        "duration": round(float(seconds or 0) * 1000),
        "cid": int(cid or 0),
        "section": section,
    }


def resource_item(v):
    return {
        "uid": v.uid,
        "title": v.title,
        "source": v.source,
        "duration": v.duration_ms,
        "cid": v.cid,
        "section": "",
    }


def parse_meta(meta, bv, kind="auto"):
    season = meta.get("ugc_season") or {}
    pages = meta.get("pages") or []
    if kind == "auto":
        kind = "parts" if len(pages) > 1 or not season.get("sections") else "season"
    rows = []
    if kind == "parts":
        for i, p in enumerate(pages, 1):
            title = p.get("part") if len(pages) > 1 else meta.get("title")
            rows.append(item(bv, int(p.get("page") or i), p["cid"], title, p.get("duration")))
        return "parts:" + bv, meta.get("title") or bv, kind, rows, len(pages)
    check(kind == "season" and season.get("sections"), "没有发现可用的 B 站合集目录。")
    for section in season["sections"]:
        for ep in section.get("episodes", []):
            page = ep.get("page") or {}
            arc = ep.get("arc") or {}
            code = ep.get("bvid") or arc.get("bvid")
            if not code:
                continue
            n = int(page.get("page") or 1)
            rows.append(
                item(
                    code,
                    n,
                    ep.get("cid") or page.get("cid"),
                    ep.get("title") or arc.get("title"),
                    page.get("duration") or arc.get("duration"),
                    section.get("title", ""),
                )
            )
    return (
        "season:" + str(season.get("id") or bv),
        season.get("title") or bv,
        kind,
        rows,
        int(season.get("ep_count") or len(rows)),
    )


def custom_item(store, src):
    v = store.get(src)
    if v:
        return resource_item(v)
    if src.startswith(("https://", "http://")):
        bv, p = adapters.parse_bv(src)
        old = store.get(f"bilibili:{bv}:p{p}")
        if old:
            return resource_item(old)
        meta = adapters.api("web-interface/view", bvid=bv)
        rows = parse_meta(meta, bv, "parts")[3]
        check(p <= len(rows), "找不到指定的分 P。")
        return rows[p - 1]
    path = Path(src).resolve()
    check(path.is_file(), "本地课程文件不存在。")
    return {
        "uid": "local:" + digest(path),
        "title": path.stem,
        "source": str(path),
        "duration": 0,
        "cid": 0,
        "section": "",
    }


def register(store, sources, kind, name):
    check(kind in ("auto", "parts", "season", "list"), "kind 可为 auto / parts / season / list。")
    src = sources[0]
    first = store.get(src)
    base = first.source if first else src
    if len(sources) == 1 and kind != "list" and base.startswith(("https://", "http://")):
        bv, _ = adapters.parse_bv(base)
        identity, title, kind, rows, expected = parse_meta(
            adapters.api("web-interface/view", bvid=bv), bv, kind
        )
    else:
        check(kind in ("list", "auto"), "多资源或本地课程使用 list。")
        if len(sources) == 1 and not first and Path(base).is_dir():
            folder = Path(base).resolve()

            def natural(path):
                return [
                    int(w) if w.isdigit() else w.casefold() for w in re.split(r"(\d+)", path.name)
                ]

            sources = [
                str(f)
                for f in sorted(folder.iterdir(), key=natural)
                if f.is_file()
                and f.suffix.lower()
                in {".mp4", ".mkv", ".webm", ".mov", ".flv", ".avi", ".m4v", ".ts"}
            ]
            title = folder.name
            identity = "dir:" + digest(folder)
        else:
            title = "自定义播放列表"
            identity = "list:" + digest(sources)
        kind = "list"
        rows = [custom_item(store, s) for s in sources]
        expected = len(rows)
    check(rows, "目录为空，未改动原有记录。")
    if name:
        check(len(name) <= 160, "标题过长。")
    warnings = []
    if expected > len(rows):
        warnings.append(f"平台声明 {expected} 集，当前目录可读 {len(rows)} 集。")
    with store.db:
        store.db.execute(
            "INSERT OR IGNORE INTO courses(identity,title,kind) VALUES(?,?,?)",
            (identity, name or title, kind),
        )
        code = store.db.execute("SELECT id FROM courses WHERE identity=?", (identity,)).fetchone()[
            0
        ]
        key = f"c{code}"
        previous = entries(store, key)
        if kind != "list" and previous and len(previous) > len(rows):
            return key, ["本次返回的目录比已有目录短，保留旧目录以防进度丢失。"]
        if name:
            store.db.execute("UPDATE courses SET title=? WHERE id=?", (name, code))
        old = {(r["uid"], r["cid"]): r for r in previous}
        store.db.execute("DELETE FROM lessons WHERE course=?", (code,))
        for pos, row in enumerate(rows, 1):
            v = store.get(row["uid"])
            prev = old.get((row["uid"], row["cid"]), {})
            state = prev.get("state", "pending")
            if v and v.caption_state == "ready" and (not row["cid"] or v.cid == row["cid"]):
                state = "ready"
            store.db.execute(
                "INSERT INTO lessons VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    code,
                    pos,
                    row["uid"],
                    row["title"],
                    row["source"],
                    row["duration"],
                    row["cid"],
                    row["section"],
                    state,
                    prev.get("progress", "unread"),
                ),
            )
    return key, warnings


def catalog(store, source, kw):
    offset, limit = kw.get("offset", 0), kw.get("limit", 20)
    check(0 <= offset and 1 <= limit <= 100, "offset 非负，limit 在 1..100。")
    if not source:
        lists = store.db.execute(
            "SELECT c.id,c.title,c.kind,count(l.pos) FROM courses c JOIN lessons l ON l.course=c.id GROUP BY c.id ORDER BY c.id LIMIT ? OFFSET ?",
            (limit + 1, offset),
        ).fetchall()
        return {
            "kind": "courses",
            "total": store.db.execute("SELECT count(*) FROM courses").fetchone()[0],
            "items": [
                {"ref": f"c{idx}", "title": t, "kind": k, "count": n}
                for idx, t, k, n in lists[:limit]
            ],
            "next_offset": offset + limit if len(lists) > limit else None,
        }
    if re.fullmatch(r"c\d+", source) and not kw.get("more"):
        key, warnings = source, []
    else:
        key, warnings = register(
            store, [source, *(kw.get("more") or [])], kw.get("kind", "auto"), kw.get("title")
        )
    title, kind = course_info(store, key)
    rows = entries(store, key)
    if kw.get("mark"):
        state = kw.get("state")
        check(state in ("unread", "reading", "done"), "进度可为 unread / reading / done。")
        ids = positions(kw["mark"], len(rows))
        with store.db:
            store.db.executemany(
                "UPDATE lessons SET progress=? WHERE course=? AND pos=?",
                [(state, number(key), i) for i in ids],
            )
        rows = entries(store, key)
    for r in rows:
        known = store.get(r["uid"])
        if known and (not r["cid"] or known.cid == r["cid"]):
            if known.caption_state == "ready":
                r["state"] = "ready"
            elif r["state"] == "ready":
                r["state"] = known.caption_state
    return {
        "kind": "course",
        "catalog_type": kind,
        "alias": key,
        "title": title,
        "total": len(rows),
        "warnings": warnings,
        "indexed": sum(r["state"] == "ready" for r in rows),
        "done": sum(r["progress"] == "done" for r in rows),
        "items": [
            {
                "ref": f"{key}/{r['pos']}",
                "title": r["title"],
                "section": r["section"],
                "duration": stamp(r["duration"]) if r["duration"] else None,
                "captions": r["state"],
                "progress": r["progress"],
            }
            for r in rows[offset : offset + limit]
        ],
        "next_offset": offset + limit if len(rows) > offset + limit else None,
    }


def index(store, key, cfg, kw):
    rows = entries(store, key)
    ids = positions(kw.get("episodes"), len(rows))
    limit = kw.get("limit", 10)
    check(1 <= limit <= 500, "每次 index 可选择 1..500 集。")
    stats = {"processed": 0, "reused": 0, "ready": 0, "pending": 0, "media_bytes": 0}
    if not kw.get("refresh"):
        rows.sort(key=lambda r: r["state"] not in ("pending", "ready", "reading"))
    errors = []
    ctx = None
    with ExitStack() as stack:
        for position, row in enumerate(rows):
            i = row["pos"]
            if i not in ids:
                continue
            v = store.get(row["uid"])
            islocal = row["uid"].startswith("local:")
            cached = bool(
                v and v.caption_state == "ready" and (not row["cid"] or row["cid"] == v.cid)
            )
            if islocal and v and not kw.get("refresh") and Path(v.source).is_file():
                side = adapters.subtitles.sidecar(
                    Path(v.source),
                    v.subtitle_file if v.subtitle_file and Path(v.subtitle_file).exists() else None,
                )
                if adapters.local_version(Path(v.source), side) == v.version:
                    if v.caption_state == "ready":
                        stats["ready"] += 1
                        stats["reused"] += 1
                    else:
                        errors.append([i, v.caption_state])
                    continue
            if cached and not kw.get("refresh") and not islocal:
                stats["reused"] += 1
                stats["ready"] += 1
                continue
            if row["state"] == "empty" and not kw.get("refresh") and not islocal:
                errors.append([i, "empty"])
                continue
            if not kw.get("full") and stats["processed"] >= limit:
                stats["pending"] += 1
                continue
            stats["processed"] += 1
            try:
                if islocal:
                    from .service import resolve

                    v, _ = resolve(
                        store, v.alias if v else row["source"], cfg, kw.get("refresh", False)
                    )
                    state = v.caption_state
                    if Path(row["source"]).exists():
                        with store.db:
                            store.db.execute(
                                "UPDATE lessons SET duration=? WHERE course=? AND pos=?",
                                (v.duration_ms, number(key), i),
                            )
                else:
                    bv, p = adapters.parse_bv(row["source"])
                    if not v or row["cid"] != v.cid:
                        cid, ms = row["cid"], row["duration"]
                        if not cid or not ms:
                            info = adapters.api("web-interface/view", bvid=bv)["pages"][p - 1]
                            cid, ms = int(info["cid"]), round(info["duration"] * 1000)
                        v = Resource(
                            uid=row["uid"],
                            source=row["source"],
                            platform="bilibili",
                            title=row["title"],
                            duration_ms=ms,
                            version=digest(bv, p, cid, ms),
                            p=p,
                            cid=cid,
                            caption_state="unavailable",
                        )
                    if ctx is None and tracks.signed_in():
                        ctx = stack.enter_context(platform_captions.browser_context())
                    cues, label, state = platform_captions.discover(bv, v.cid, ctx=ctx)
                    v.caption_probe = state
                    if cues:
                        v.caption_source = label
                        v.caption_state = "ready"
                    store.save(v, cues or None)
                    time.sleep(0.25)
                if state == "ready":
                    stats["ready"] += 1
                else:
                    errors.append([i, state])
            except (Failure, ValueError, LookupError, ImportError, OSError) as e:
                state = getattr(e, "code", "failed")
                errors.append([i, state])
            with store.db:
                store.db.execute(
                    "UPDATE lessons SET state=? WHERE course=? AND pos=?", (state, number(key), i)
                )
            if state in ("login_required", "BROWSER", "LOGIN_REQUIRED") or (
                len(errors) >= 3 and all(reason == "failed" for _, reason in errors[-3:])
            ):
                stats["pending"] += sum(later["pos"] in ids for later in rows[position + 1 :])
                break
    return dict(
        kind="index",
        alias=key,
        total=len(ids),
        **stats,
        failed=len(errors),
        failures=errors[:12],
        warnings=(["部分集未取得字幕，已保留进度。"] if errors else [])
        + (["还有未处理集，使用 --episodes 指定范围或 --full 继续。"] if stats["pending"] else []),
    )


def search(store, key, query, kw, cfg):
    rows = entries(store, key)
    terms = query.casefold().split()
    limit, offset = kw.get("limit", 20), kw.get("offset", 0)
    check(terms and 0 < limit <= 100 and offset >= 0, "请检查关键词、offset 和 limit。")
    ids = positions(kw.get("episodes"), len(rows))
    check(not kw.get("interval"), "跨集检索请用 --episodes 选择集数。")
    method = kw.get("method", "auto")
    check(method in tracks.METHODS, "字幕轨道不支持。")
    results = []
    remaining = cfg.max_chars
    found = indexed = 0
    for r in rows:
        if r["pos"] not in ids:
            continue
        ref = f"{key}/{r['pos']}"
        title = r["title"]
        v = store.get(r["uid"])
        if v and r["cid"] and v.cid != r["cid"]:
            v = None
        hits = []
        if all(term in (title + " " + r["section"]).casefold() for term in terms):
            hits.append(("title", 0, title))
        if v:
            selected = store.method(v, 0, v.duration_ms, method)
            if selected == "native":
                indexed += int(v.caption_state == "ready")
                cur = store.db.execute(
                    "SELECT start,text FROM cues WHERE uid=? AND version=? ORDER BY start",
                    (v.uid, v.version),
                )
            else:
                indexed += int(selected in store.track_summary(v))
                cur = store.db.execute(
                    "SELECT start,body FROM recognition WHERE uid=? AND version=? AND method=? ORDER BY start",
                    (v.uid, v.version, selected),
                )
            prev, prevtime = "", 0
            for t, body in cur:
                if all(q in body.casefold() for q in terms):
                    hits.append((selected, t, body))
                elif (
                    prev
                    and t - prevtime <= 5000
                    and not all(q in prev.casefold() for q in terms)
                    and all(q in (prev + body).casefold() for q in terms)
                ):
                    hits.append((selected, prevtime, prev + " " + body))
                prev, prevtime = body, t
        for track, t, body in hits:
            found += 1
            if found <= offset or len(results) >= limit or remaining < 64:
                continue
            text = body[: min(200, remaining)]
            results.append(
                {
                    "ref": ref,
                    "title": title[:56],
                    "time": stamp(t) if track != "title" else None,
                    "track": track,
                    "text": text,
                    "link": (r["source"] + f"&t={t // 1000}")
                    if r["uid"].startswith("bilibili:")
                    else None,
                }
            )
            remaining -= len(text)
    return {
        "kind": "matches",
        "alias": key,
        "total": found,
        "items": results,
        "indexed": indexed,
        "lessons": len(ids),
        "next_offset": offset + len(results) if found > offset + len(results) else None,
        "warnings": ["部分集还没有这条文字轨，目录仍已纳入搜索。"] if indexed < len(ids) else [],
    }
