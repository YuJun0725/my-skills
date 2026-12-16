"""Bilibili caption discovery. The browser owns the optional login state."""

import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from . import media, subtitles
from .core import Failure, check

HINTS = {
    "login_required": "B 站要求登录查看字幕列表。可运行 videoknown login 完成授权，再用 captions ID --browser。",
    "empty": "平台没有列出可用字幕，仍可能存在画面硬字幕。",
    "failed": "未能确认平台字幕，请检查网络、访问权限或稍后重试。",
    "track_failed": "已发现字幕轨，但字幕文件读取失败。可重试或用 --subtitle 导入。",
}
MAX_SIZE = 16_000_000


def profile():
    return (
        Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local" / "share")
        / "VideoKnown"
        / "BiliProfile"
    )


@contextmanager
def browser_context(interactive=False):
    """Only a dedicated profile. Do not open, copy or export a user's existing browser stores."""
    from playwright.sync_api import Error, sync_playwright

    folder = profile()
    check(
        interactive or (folder / ".authorized").is_file(), HINTS["login_required"], "LOGIN_REQUIRED"
    )
    try:
        with sync_playwright() as pw:
            try:
                ctx = pw.chromium.launch_persistent_context(
                    str(folder),
                    channel="msedge",
                    headless=not interactive,
                    accept_downloads=False,
                    args=["--disable-sync", "--no-first-run"],
                )
            except Error:
                raise Failure("BROWSER", "请检查是否已安装 Edge 和专用窗口是否被占用。") from None
            try:
                yield ctx
            finally:
                ctx.close()
    except Error:
        raise Failure("BROWSER", "专用浏览器已关闭或平台请求失败。请重试。") from None


def login():
    """Only ever launched by the user explicitly selecting login."""
    from playwright.sync_api import Error

    with browser_context(True) as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(
            "https://passport.bilibili.com/login", wait_until="domcontentloaded", timeout=45000
        )
        page.bring_to_front()
        deadline = time.monotonic() + 420
        while time.monotonic() < deadline:
            if page.is_closed():
                break
            try:
                result = ctx.request.get(
                    "https://api.bilibili.com/x/web-interface/nav", timeout=7000, max_redirects=0
                )
                try:
                    logged = result.ok and result.json().get("data", {}).get("isLogin") is True
                finally:
                    result.dispose()
                if logged:
                    (profile() / ".authorized").touch()
                    return
            except (Error, ValueError, AttributeError):
                pass
            time.sleep(4)
    raise Failure("LOGIN_REQUIRED", "未完成登录，原有字幕和本地识别结果已保留。")


def _track_url(raw):
    raw = "https:" + raw if raw.startswith("//") else raw
    u = urlsplit(raw)
    allowed = (
        "hdslb.com",
        "bilibili.com",
        "biliapi.net",
        "bilivideo.com",
        "bilibili.tv",
        "biliapi.com",
    )
    check(
        u.scheme == "https"
        and not u.username
        and not u.password
        and u.port in (None, 443)
        and any((u.hostname or "").endswith("." + d) for d in allowed),
        "字幕来源不支持。",
        "TRACK_URL",
    )
    return raw


def _get(url, ctx):
    # Endpoint and subtitle CDN are checked separately. Do not log signed URLs.
    if ctx:
        response = ctx.request.get(
            url, headers={"Referer": media.REFERER}, max_redirects=0, timeout=15000
        )
        try:
            check(response.status == 200, "字幕读取失败。", "NETWORK")
            check(int(response.headers.get("content-length", "0")) <= MAX_SIZE, "字幕文件过大。")
            body = response.body()
        finally:
            response.dispose()
    else:
        import requests

        with requests.get(
            url,
            headers={"Referer": media.REFERER, "User-Agent": media.UA},
            stream=True,
            allow_redirects=False,
            timeout=(6, 12),
        ) as response:
            check(response.status_code == 200, "字幕读取失败。", "NETWORK")
            body = bytearray()
            for block in response.iter_content(65536):
                check(len(body) + len(block) <= MAX_SIZE, "字幕文件过大。")
                body.extend(block)
    check(len(body) <= MAX_SIZE, "字幕文件过大。")
    return body.decode("utf-8-sig")


def priority(item):
    lang, automatic = item[:2]
    return ("zh" not in lang.lower(), automatic, "hans" not in lang.lower(), lang)


def tracks(data, info):
    entries = []
    for row in (data.get("subtitle") or {}).get("subtitles") or []:
        if isinstance(row, dict) and row.get("subtitle_url"):
            name = str(row.get("lan") or "und")
            entries.append(
                (
                    name,
                    bool(row.get("ai_type") or name.startswith("ai-")),
                    "json",
                    None,
                    row["subtitle_url"],
                )
            )
    for field in ("subtitles", "automatic_captions"):
        for lang, items in (info.get(field) or {}).items():
            if lang == "danmaku":
                continue
            for t in items:
                ext = str(t.get("ext", "json")).lower()
                if ext in ("vtt", "srt", "json", "bcc") and (t.get("data") or t.get("url")):
                    entries.append(
                        (
                            lang,
                            field == "automatic_captions" or lang.startswith("ai-"),
                            ext,
                            t.get("data"),
                            t.get("url"),
                        )
                    )
    return sorted(entries, key=priority)


def discover(bv, cid, info=None, ctx=None):
    """Return cues, safe track label and reason; empty and gated are distinct."""
    data = None
    if cid:
        endpoint = "https://api.bilibili.com/x/player/wbi/v2?" + urlencode({"bvid": bv, "cid": cid})
        try:
            reply = json.loads(_get(endpoint, ctx))
            if reply.get("code") == 0 and isinstance(reply.get("data"), dict):
                data = reply["data"]
        except Exception:  # noqa: BLE001,S110 - avoid leaking request details
            pass
    options = tracks(data or {}, info or {})
    for name, automatic, ext, inline, url in options:
        try:
            raw = inline or _get(_track_url(url), ctx)
            if raw.lstrip().startswith("{"):
                ext = "json"
            cues = subtitles.load(raw, ext)
            if cues:
                name = re.sub(r"[^A-Za-z0-9_-]", "", name)[:32]
                return cues, f"bili:{'auto' if automatic else 'standard'}:{name}", "ready"
        except Exception:  # noqa: BLE001,S112 - skip corrupt or inaccessible tracks
            continue
    if options:
        return [], "", "track_failed"
    if data is None:
        return [], "", "failed"
    if data.get("need_login_subtitle"):
        return [], "", "login_required"
    if not isinstance((data.get("subtitle") or {}).get("subtitles"), list):
        return [], "", "failed"
    return [], "", "empty"
