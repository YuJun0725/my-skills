"""Native captions first, then OCR and optional, explicitly scoped ASR."""

import os
import re

from . import recognition
from .adapters import api, parse_bv
from .core import Failure, box, check, digest, span, stamp
from .platform_captions import HINTS, browser_context, discover, profile
from .stream import Reader

METHODS = ("auto", "native", "ocr", "asr", "screen", "cached")


def signed_in():
    return os.getenv("VIDEOKNOWN_NO_BROWSER") != "1" and (profile() / ".authorized").is_file()


def refresh_native(v, store, browser=False):
    if v.platform != "bilibili":
        return []
    bv, p = parse_bv(v.source)
    cid = v.cid or api("web-interface/view", bvid=bv)["pages"][p - 1]["cid"]
    if browser:
        with browser_context() as ctx:
            rows, label, probe = discover(bv, cid, ctx=ctx)
    else:
        rows, label, probe = discover(bv, cid)
    v.caption_probe = probe
    if rows:
        v.caption_source = label
        v.caption_state = "ready"
    store.save(v, rows or None)
    if rows:
        return []
    warnings = [HINTS[probe]]
    if v.caption_state == "ready":
        warnings.append("保留之前成功缓存的原字幕。")
    return warnings


def native_when_possible(v, store, forced=False):
    if v.platform != "bilibili":
        return []
    if forced:
        check(os.getenv("VIDEOKNOWN_NO_BROWSER") != "1", "当前环境已禁用浏览器。")
        return refresh_native(v, store, True)
    if v.caption_state == "ready":
        return []
    if v.caption_probe == "unchecked":
        refresh_native(v, store)
    if v.caption_probe in ("login_required", "track_failed", "failed") and signed_in():
        try:
            return refresh_native(v, store, True)
        except Failure as err:
            return [str(err)]
        except ImportError:
            return ["未安装浏览器扩展组件，仍可使用公开字幕和本地识别。"]
    return [] if v.caption_state == "ready" else [HINTS.get(v.caption_probe, HINTS["failed"])]


def collect(store, v, cmd, cfg, kw, answer, stats, warnings):
    method = kw.get("method", "auto")
    check(method in METHODS, "请选择 auto/native/ocr/asr/screen。")
    if cmd == "captions" and method == "cached":
        kw["cached"] = True
        method = "ocr"
    if kw.get("browser"):
        check(
            v.platform == "bilibili" and method in ("native", "auto"),
            "--browser 只用于 B 站的原生字幕。",
        )
    if (
        method in ("native", "auto")
        and cmd != "status"
        and (v.caption_state != "ready" or kw.get("browser"))
    ):
        warnings.extend(native_when_possible(v, store, kw.get("browser", False)))
    a, b = span(kw.get("interval"), v.duration_ms)
    if cmd == "captions":
        wanted = method
        if method == "auto":
            method = "native" if v.caption_state == "ready" else "ocr"
        if method != "native":
            if not kw.get("interval") and not kw.get("full") and not kw.get("cached"):
                b = min(b, 60000)
            if kw.get("cached"):
                check(method == "ocr", "--cached 只处理之前保存的底部字幕截图。")
            details = recognize(store, v, cfg, kw, a, b, method)
            stats.update(details)
            if kw.get("cached"):
                method = "cached"
            if wanted == "auto" and kw.get("allow_asr") and details["detected"] == 0:
                stats["ocr_attempt"] = dict(details)
                method = "asr"
                stats.update(recognize(store, v, cfg, kw, a, b, method))
                stats["media_bytes"] += details["media_bytes"]
            if stats["detected"] == 0:
                warnings.append(
                    "所选区域未识别到可靠的文本。可调整 ROI，或用 --method asr 转录有讲解的片段。"
                    if method != "asr"
                    else "此区间未识别到人声。"
                )
    else:
        method = store.method(v, a, b, method)
    if method == "native" and v.caption_state != "ready":
        warnings.append("无独立字幕，可按需运行 captions --method ocr 或 asr。")
    if method != "native":
        warnings.append("本地识别结果为估计，可能仅覆盖部分区间。")
    limit = kw.get("limit", 20)
    offset = kw.get("offset", 0)
    check(1 <= limit <= 100 and offset >= 0, "limit 为 1..100，offset 非负。")
    query = kw.get("query", "")
    if cmd == "search":
        check(query.strip(), "请提供关键词。")
    lines, nxt = store.lines(v, a, b, query, offset, limit, cfg.max_chars, method)
    answer.update(
        lines=lines,
        next_offset=nxt,
        track=method,
        caption_source=v.caption_source if method == "native" else method,
        captions=v.caption_state if method == "native" else "derived",
        caption_probe=v.caption_probe,
        scope=[stamp(a), stamp(b)],
    )


def recognize(store, v, cfg, kw, a, b, method):
    fps = kw.get("fps", 1.0)
    check(0.2 <= fps <= 4, "OCR 采样率范围 0.2..4。")
    screen = method == "screen"
    roi = box(kw.get("roi") or ("0,0,1,1" if screen else "0,0.79,1,0.98"))
    language = kw.get("language", "zh")
    check(re.fullmatch(r"auto|[a-z]{2,3}", language), "请用 zh / en / auto 等语言代码。")
    device = kw.get("device", "cpu")
    check(device in ("cpu", "cuda"), "仅支持 cpu 或 cuda。")
    cached = kw.get("cached", False) and method == "ocr"
    check(not (cached and kw.get("roi")), "--cached 仅复用已有字幕区，不能另指定 ROI。")
    sig = (
        digest("speech-3", device, language)
        if method == "asr"
        else digest("recognize-2", method, roi, fps, device, language, cached)
    )
    stats = {"cache_hit": True, "detected": 0, "media_bytes": 0, "sampled": 0, "temporary": False}
    if cached:
        # Mark the timestamps covered by existing strips, never report them as dense OCR.
        samples = list(recognition.cached_samples(v, a, b))
        check(samples, "该区间没有可复用的字幕条截图。", "NO_CACHED_SAMPLES")
        sig = digest(sig, [n for n, _ in samples])
        method = "cached"
        previous = store.recognized(v, method, a, b, sig)
        if previous is not None and not kw.get("refresh"):
            return {**stats, **previous}
        rows = recognition.ocr_lines(samples, 1, b)
        store.save_recognition(
            v, method, a, b, sig, rows, {"sampled": len(samples), "detected": len(rows)}
        )
        return {**stats, "cache_hit": False, "sampled": len(samples), "detected": len(rows)}
    with Reader(v, cfg, False, False, audio=method == "asr") as reader:
        for lo in range(a, b, 60000):
            hi = min(lo + 60000, b)
            detail = store.recognized(v, method, lo, hi, sig)
            if detail is None or kw.get("refresh"):
                stats["cache_hit"] = False
                if method == "asr":
                    rows, device_used = recognition.speech_range(reader, lo, hi, language, device)
                    detail = {
                        "detected": len(rows),
                        "device": device_used,
                        "model": "faster-whisper-base",
                    }
                else:
                    rows, sampled = recognition.ocr_range(reader, lo, hi, roi, fps, screen)
                    detail = {
                        "detected": len(rows),
                        "sampled": sampled,
                        "model": "rapidocr",
                        "fps": fps,
                        "roi": roi,
                    }
                store.save_recognition(v, method, lo, hi, sig, rows, detail)
            stats["detected"] += detail["detected"]
            stats["sampled"] += detail.get("sampled", 0)
            stats.update({k: val for k, val in detail.items() if k not in ("detected", "sampled")})
        stats.update(reader.stats)
    return stats
