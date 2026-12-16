"""Local files and public Bilibili BV pages. Never persist signed media URLs."""

import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import media, subtitles
from .core import Failure, Resource, check, digest, duration


def local(path, cfg, sub=None):
    path = Path(path).resolve()
    check(path.is_file(), "找不到本地文件或别名，请先 open。", "NOT_FOUND")
    check(
        path.suffix.lower() in (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".ts", ".flv"),
        "仅支持本地视频文件，请勿传入播放列表。",
    )
    video_duration, chapters, embedded = media.probe(path, cfg.timeout)
    side = subtitles.sidecar(path, sub)
    warnings = []
    try:
        cues = subtitles.local_cues(side) if side else []
        if not side and embedded is not None:
            cues = subtitles.load(media.embedded(path, embedded, cfg.timeout), "srt")
        status = "ready" if cues else "none"
    except Failure as e:
        warnings.append(str(e))
        cues, status = [], "unavailable"
    v = Resource(
        uid="local:" + digest(path),
        source=str(path),
        platform="local",
        title=path.stem,
        duration_ms=video_duration,
        version=local_version(path, side),
        chapters=chapters,
        caption_state=status,
        caption_source="sidecar" if side else "embedded" if embedded is not None else "",
        subtitle_file=str(side or ""),
    )
    return v, cues, warnings


def local_version(path, side=None):
    return digest(*[(str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in (path, side) if p])


def safe_description(text):
    """Store link origins and ordinary paths only. Strip URL query and fragment values."""

    def link(m):
        try:
            u = urlsplit(m[0])
            if not u.hostname or u.username or u.password:
                return "[链接]"
            return f"{u.scheme}://{u.hostname}{u.path}"
        except ValueError:
            return "[链接]"

    return re.sub(r"https?://[^\s，。；）]+", link, str(text or ""))[:12000]


def parse_bv(url):
    parts = urlsplit(url)
    match = re.fullmatch(r"/video/(BV[A-Za-z0-9]{10})/?", parts.path)
    check(
        parts.scheme in ("http", "https")
        and parts.hostname in ("www.bilibili.com", "m.bilibili.com", "bilibili.com")
        and match,
        "首版网络地址仅支持 bilibili.com/video/BV… ，短链接请先展开。",
        "UNSUPPORTED",
    )
    page = parse_qs(parts.query).get("p", ["1"])[0]
    check(re.fullmatch(r"[1-9]\d{0,4}", page), "无效的分 P 编号。")
    return match[1], int(page)


def api(endpoint, **params):
    import requests

    try:
        with requests.get(
            "https://api.bilibili.com/x/" + endpoint,
            params=params,
            headers={"User-Agent": media.UA, "Referer": media.REFERER},
            timeout=(6, 12),
            allow_redirects=False,
        ) as resp:
            resp.raise_for_status()
            result = resp.json()
        check(
            result.get("code") == 0 and result.get("data"),
            "B 站未开放资源或需在播放器中确认权限。",
            "PLATFORM",
        )
        return result["data"]
    except (requests.RequestException, ValueError, TypeError, AttributeError):
        raise Failure("NETWORK", "无法访问 B 站公开资源，请检查网络或使用浏览器查看。") from None


class Quiet:
    def debug(self, *args):
        pass

    def warning(self, *args):
        pass

    def error(self, *args):
        pass


def ytdlp(url):
    import yt_dlp

    try:
        with yt_dlp.YoutubeDL(
            {
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "writesubtitles": True,
                "skip_download": True,
                "ignoreconfig": True,
                "socket_timeout": 10,
                "retries": 0,
                "extractor_retries": 0,
                "logger": Quiet(),
                "cachedir": False,
            }
        ) as d:
            info = d.extract_info(url, download=False)
        check(isinstance(info, dict) and info.get("duration"), "需要可访问的普通视频。", "PLATFORM")
        return info
    except Exception:  # noqa: BLE001 - extractor errors can contain private URLs
        raise Failure("PLATFORM", "视频解析失败，请检查公开访问权限或从宿主浏览器查看。") from None


def bili(url, sub=None):
    bv, p = parse_bv(url)
    safe = f"https://www.bilibili.com/video/{bv}?p={p}"
    warnings = []
    cid = 0
    try:
        meta = api("web-interface/view", bvid=bv)
        pages = meta["pages"]
        check(len(pages) >= p, "该视频没有此分 P。")
        cid = int(pages[p - 1]["cid"])
    except (Failure, KeyError, TypeError):
        meta = None
    try:
        info = ytdlp(safe)
    except Failure:
        if not cid:
            raise
        info = {"title": meta["title"], "duration": pages[p - 1]["duration"]}
        warnings.append("仅取得平台元信息，字幕暂不可用，画面需单独验证。")
    from .platform_captions import HINTS, discover

    if sub:
        side = subtitles.sidecar(None, sub)
        cues = subtitles.local_cues(side)
        check(cues, "字幕为空。", "BAD_CAPTIONS")
        trackname, probe = "sidecar", "imported"
    else:
        cues, trackname, probe = discover(bv, cid, info)
        if not cues:
            warnings.append(HINTS[probe])
    d = duration(info["duration"])
    v = Resource(
        uid=f"bilibili:{bv}:p{p}",
        source=safe,
        platform="bilibili",
        description=safe_description((meta or {}).get("desc") or info.get("description")),
        p=p,
        cid=cid,
        title=info.get("title") or bv,
        duration_ms=d,
        version=digest(bv, p, cid, d),
        chapters=[
            {
                "start_ms": round(c["start_time"] * 1000),
                "end_ms": round(c["end_time"] * 1000),
                "title": c.get("title", ""),
            }
            for c in (info.get("chapters") or [])
            if c.get("end_time")
        ],
        caption_state="ready" if cues else "unavailable",
        caption_source=trackname,
        caption_probe=probe,
    )
    return v, cues, warnings


def stream_urls(v, high, audio=False):
    """Prefer Bilibili DASH CDN backups, then try a fresh extractor resolution."""
    bv, p = parse_bv(v.source)
    streams = []
    try:
        cid = v.cid or api("web-interface/view", bvid=bv)["pages"][p - 1]["cid"]
        info = api("player/playurl", bvid=bv, cid=cid, fnval=16, qn=80 if high else 64)
        for item in info["dash"]["audio" if audio else "video"]:
            for url in [
                *(item.get("backupUrl") or item.get("backup_url") or []),
                item.get("baseUrl") or item.get("base_url"),
            ]:
                streams.append(
                    (item["bandwidth"] if audio else item["height"], item.get("codecs", ""), url)
                )
    except (Failure, LookupError, TypeError):
        pass
    if not streams:
        streams = [
            (
                int((f.get("abr") or 64) * 1000) if audio else f["height"],
                f.get("acodec" if audio else "vcodec", ""),
                f["url"],
            )
            for f in ytdlp(v.source).get("formats", [])
            if f.get("url")
            and (
                (audio and f.get("acodec") not in (None, "none")) or (not audio and f.get("height"))
            )
        ]

    def rank(s):
        h, codec, url = s
        return (
            abs(h - 64000) if audio else -h if high else abs(h - 360),
            not codec.startswith("avc"),
            urlsplit(url).port not in (None, 443),
        )

    found = []
    for h, codec, url in sorted((s for s in streams if s[2]), key=rank):
        u = urlsplit(url)
        if (
            u.scheme == "https"
            and (u.hostname or "").endswith((".bilivideo.com", ".bilivideo.cn", ".mountaintoys.cn"))
            and url not in found
        ):
            found.append(url)
    check(found, "未取得可用 HTTPS 视频流，请在播放器中检查。", "NO_STREAM")
    return found[:3]
