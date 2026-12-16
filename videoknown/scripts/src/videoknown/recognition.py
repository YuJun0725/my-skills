"""Local-only OCR and speech recognition. No generated files or model downloads."""

import json
import math
import re
from functools import lru_cache

from .core import HOME, Failure, check, ms


@lru_cache(maxsize=1)
def ocr_model():
    from rapidocr import RapidOCR

    return RapidOCR(
        params={
            "Global.log_level": "critical",
            "EngineConfig.onnxruntime.intra_op_num_threads": 3,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    )


def extract_text(image, screen=False):
    """Prefer the largest central caption line. Screen mode retains all detected lines."""
    out = ocr_model()(image, use_cls=False)
    if not out.txts:
        return "", 0
    h, w = image.shape[:2]
    regions = []
    for box, text, score in zip(out.boxes, out.txts, out.scores):
        if score < 0.60 or not text.strip():
            continue
        if not screen and len(text.strip()) == 1 and score < 0.92:
            continue
        x1, y1 = box.min(axis=0)
        x2, y2 = box.max(axis=0)
        regions.append(
            (
                float(x1),
                float((y1 + y2) / 2),
                float(x2 - x1),
                float(y2 - y1),
                text.strip(),
                float(score),
            )
        )
    if not regions:
        return "", 0
    if not screen:
        # Group Chinese fragments split by spaces or changes in script on a single baseline.
        focus = max(
            regions, key=lambda r: r[2] * r[3] * r[5] * (1 - abs((r[0] + r[2] / 2) / w - 0.5))
        )
        regions = [
            r
            for r in regions
            if abs(r[1] - focus[1]) < max(4, focus[3] * 0.48)
            and r[3] > max(0.08 * h, focus[3] * 0.52)
        ]
        regions.sort(key=lambda r: r[0])
    if not regions:
        return "", 0
    return " ".join(r[4] for r in regions), round(sum(r[5] for r in regions) / len(regions), 3)


def cached_samples(v, a, b):
    import numpy as np
    from cv2 import IMREAD_COLOR, imdecode

    paths = {}
    for manifest in v.folder.glob("*.json"):
        try:
            obj = json.loads(manifest.read_text("utf8"))
            if obj["roi"][1] < 0.70 or obj["roi"][3] - obj["roi"][1] > 0.30:
                continue
            for row in obj["samples"]:
                t = ms(row["time"])
                if not a <= t < b or not re.fullmatch(r"[0-9a-f]{24}-\d+\.jpg", row["file"]):
                    continue
                p = v.folder / row["file"]
                if p.is_file() and not p.is_symlink():
                    paths[t] = p
        except (KeyError, ValueError, TypeError, Failure):
            continue
    for t, path in sorted(paths.items()):
        img = imdecode(np.frombuffer(path.read_bytes(), np.uint8), IMREAD_COLOR)
        if img is not None:
            yield t, img


def ocr_lines(samples, step, end, screen=False):
    """Each cue covers a sample interval only, never infer over a long gap."""
    rows = []
    last = None
    text, score = "", 0
    for t, img in samples:
        if img is not None:
            text, score = extract_text(img, screen)
        if not text:
            continue
        tag = "".join(text.split())
        if rows and tag == last and t <= rows[-1][1] + 80:
            rows[-1][1] = min(t + step, end)
            rows[-1][3] = min(score, rows[-1][3])
        else:
            rows.append([t, min(t + step, end), text, score])
        last = tag
    return rows


def ocr_range(reader, a, b, roi, fps, screen):
    import cv2

    step = round(1000 / fps)
    samples = 0

    def images():
        nonlocal samples
        # Bound decoded frames in memory. Reuse the same proxy across batches.
        pos = a
        while pos < b:
            n = min(12 if screen else 24, math.ceil((b - pos) / step))
            batch = reader.get(pos, 1280 if screen else 960, n, 1000 / step, roi)
            for i, img in enumerate(batch):
                samples += 1
                yield pos + step * i, img
            pos += step * n

    def changed():
        previous = None
        for t, img in images():
            small = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (256, 48))
            if previous is not None and cv2.absdiff(previous, small).max() <= 4:
                # Retain time for still subtitles without running the model again.
                yield t, None
            else:
                previous = small
                yield t, img

    rows = ocr_lines(changed(), step, b, screen)
    return rows, samples


def model_folder():
    root = HOME / "models" / "faster-whisper-base"
    check(
        all(
            (root / name).is_file()
            for name in ("config.json", "model.bin", "vocabulary.txt", "tokenizer.json")
        ),
        "缺少本地多语言 Base 模型，请运行 tools/install-asr.py。",
        "MODEL_MISSING",
    )
    return root


@lru_cache(maxsize=1)
def asr_model(device):
    from faster_whisper import WhisperModel

    return WhisperModel(
        str(model_folder()),
        device=device,
        compute_type="int8" if device == "cpu" else "int8_float16",
        cpu_threads=4,
        local_files_only=True,
    )


def _speech(audio, device, language, window):
    import numpy as np

    check(len(audio) > 0, "没有取得音频。", "NO_AUDIO")
    if float(np.max(np.abs(audio))) < 0.0005:
        return []
    engine = asr_model(device)
    segments, _ = engine.transcribe(
        audio,
        language=None if language == "auto" else language,
        beam_size=3,
        condition_on_previous_text=False,
        word_timestamps=True,
        vad_filter=True,
        initial_prompt="以下是简体中文普通话。" if language == "zh" else None,
        vad_parameters={"min_silence_duration_ms": 500},
    )
    items = []
    for seg in segments:
        words = seg.words or []
        if not words:
            if seg.text.strip() and window[0] <= (seg.start + seg.end) / 2 < window[1]:
                items.append((seg.start, seg.end, seg.text.strip(), None))
            continue
        line = []
        words = [word for word in words if window[0] <= (word.start + word.end) / 2 < window[1]]
        for i, word in enumerate(words):
            line.append(word)
            if (
                i == len(words) - 1
                or word.end - line[0].start >= 5
                or word.word.rstrip().endswith(("。", "？", "！", "?", "!", ".", "，", ","))
            ):
                text = "".join(q.word for q in line).strip()
                if text:
                    items.append(
                        (
                            line[0].start,
                            word.end,
                            text,
                            round(sum(q.probability for q in line) / len(line), 3),
                        )
                    )
                line = []
    return items


def speech_range(reader, a, b, language, device):
    """One second of audio context either side. Clip results to the requested window."""
    lo = max(0, a - 1000)
    hi = min(reader.v.duration_ms, b + 1000)
    audio = reader.pcm(lo, hi)
    try:
        items = _speech(audio, device, language, ((a - lo) / 1000, (b - lo) / 1000))
    except (RuntimeError, OSError):
        if device != "cuda":
            raise
        asr_model.cache_clear()
        device = "cpu"
        items = _speech(audio, device, language, ((a - lo) / 1000, (b - lo) / 1000))
    rows = []
    for x, y, body, score in items:
        start = max(a, lo + round(1000 * x))
        stop = min(b, lo + round(1000 * y))
        if start < stop:
            rows.append([start, stop, body, score])
    return rows, device
