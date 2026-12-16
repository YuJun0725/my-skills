import html
import json
import re
from pathlib import Path

from .core import Failure, check


def load(text, ext):
    if ext in ("json", "bcc"):
        try:
            rows = json.loads(text.lstrip("\ufeff"))["body"]
            result = []
            for row in rows:
                a, b = round(float(row["from"]) * 1000), round(float(row["to"]) * 1000)
                body = " ".join(html.unescape(row["content"]).split())
                if body and b > a >= 0:
                    result.append((a, b, body))
            return sorted(result)
        except (TypeError, KeyError, ValueError, AttributeError, OverflowError):
            raise Failure("BAD_CAPTIONS", "BCC 字幕格式不正确。") from None
    import pysubs2

    try:
        rows = pysubs2.SSAFile.from_string(text.lstrip("\ufeff"), format_=ext.lower())
    except (ValueError, TypeError, IndexError, KeyError, pysubs2.exceptions.Pysubs2Error):
        raise Failure("BAD_CAPTIONS", "字幕无法解析，请使用 UTF-8 的 SRT 或 VTT 文件。") from None
    result = []
    for row in rows:
        body = " ".join(html.unescape(re.sub(r"<[^>]+>", "", row.plaintext)).split())
        if body and row.end > row.start:
            result.append((row.start, row.end, body))
    return result


def sidecar(path, custom):
    if custom:
        p = Path(custom).resolve()
        check(
            p.is_file() and p.suffix.lower() in (".srt", ".vtt", ".bcc", ".json"),
            "请指定存在的 SRT、VTT 或 BCC/JSON 字幕。",
        )
        return p
    for suffix in (".srt", ".vtt", ".bcc", ".zh.srt", ".zh.vtt", ".en.srt", ".en.vtt"):
        p = path.with_suffix(suffix)
        if p.is_file():
            return p
    return None


def local_cues(p):
    check(p.stat().st_size <= 16_000_000, "字幕文件超过 16 MB。")
    try:
        return load(p.read_text("utf-8-sig"), p.suffix[1:])
    except UnicodeError:
        raise Failure("BAD_ENCODING", "请使用 UTF-8 字幕。") from None
