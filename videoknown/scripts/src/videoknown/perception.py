"""Uniform sampling with bounded change selection, full-image temporal context."""

import json
import os
import uuid

from .core import Failure, check, digest, stamp


def commit_bytes(dest, raw):
    temp = dest.with_suffix("." + uuid.uuid4().hex + ".new")
    try:
        temp.write_bytes(raw)
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)


def save(path, img):
    import cv2

    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    check(ok, "图片编码失败。", "IO")
    commit_bytes(path, buf.tobytes())


def select(frames, k, threshold):
    """Keep time anchors and assign the balance to visually distinct changes."""
    import cv2
    import numpy as np

    small = [
        cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (96, 54), interpolation=cv2.INTER_AREA)
        for _, img in frames
    ]

    def delta(a, b):
        return float(cv2.absdiff(small[a], small[b]).mean())

    scores = [0.0] + [round(delta(i, i - 1), 2) for i in range(1, len(small))]
    if len(frames) <= k:
        return list(range(len(frames))), scores
    chosen = {int(i) for i in np.linspace(0, len(small) - 1, max(1, (k + 1) // 2))}
    for i in sorted(range(len(small)), key=lambda i: -scores[i]):
        if len(chosen) >= k:
            break
        if scores[i] >= threshold and all(delta(i, j) >= threshold / 2 for j in chosen):
            chosen.add(i)
    return sorted(chosen), scores


def grid(frames, path, cols):
    import cv2
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    cols = min(cols, len(frames))
    cw, ch = 416, 274
    rows = (len(frames) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cw + 8, rows * ch + 56), "#101723")
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("consola.ttf", 17)
    except OSError:
        font = ImageFont.load_default(size=17)
    draw.text((14, 14), "VIDEOKNOWN    /    TIME SAMPLES", font=font, fill="#86e6cf")
    draw.text((cols * cw - 57, 14), f"{len(frames):02}x", font=font, fill="#e4e9f3")
    for i, (t, frame) in enumerate(frames):
        x = 8 + i % cols * cw
        y = 48 + i // cols * ch
        tile = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        tile.thumbnail((408, 230), Image.Resampling.LANCZOS)
        draw.rectangle((x, y, x + 407, y + 265), fill="#202c3d")
        sheet.paste(tile, (x + (408 - tile.width) // 2, y + (230 - tile.height) // 2))
        draw.text((x + 9, y + 237), f"{i + 1:02}", font=font, fill="#86e6cf")
        draw.text((x + 48, y + 237), stamp(t), font=font, fill="#ffffff")
    save(path, cv2.cvtColor(np.asarray(sheet), cv2.COLOR_RGB2BGR))


def render(reader, action, times, roi, width, k, mode, fps=None):
    v = reader.v
    cfg = reader.cfg
    key = digest("0.2.0.1", action, times, roi, width, k, mode, fps, cfg.diff, cfg.cols)
    root = v.folder

    def name(suffix):
        return root / (key + suffix)

    manifest = name(".json")
    if manifest.exists():
        old = json.loads(manifest.read_text("utf8"))
        if all((root / p).is_file() for p in old["artifacts"]):
            return project(root, old, True)
    warnings = []
    frames = []
    # Use a single decode window for nearby samples. Never sweep an entire
    # remote lecture just to retrieve widely separated points.
    if fps is not None and len(times) > 1 and (action == "watch" or times[-1] - times[0] <= 60000):
        decoded = reader.get(times[0], width, len(times), fps, roi)
        frames = list(zip(times, decoded))
        if len(frames) < len(times):
            warnings.append("片段末尾可解码帧数少于请求。")
    else:
        for t in times:
            try:
                frames.append((t, reader.get(t, width, roi=roi)[0]))
            except Failure as ex:
                if ex.code != "DECODE":
                    raise
                warnings.append(f"{stamp(t)} 未取得画面。")
    check(frames, "没有成功取到任何画面。", "DECODE")
    if action == "overview":
        keep, scores = select(frames, k, cfg.diff)
        chosen = [frames[i] for i in keep]
        changes = [
            {"time": stamp(frames[i][0]), "delta": scores[i]}
            for i in sorted(keep, key=lambda j: -scores[j])
            if scores[i] >= cfg.diff
        ][:3]
    else:
        chosen, changes = frames, []
    artifacts = []
    if action != "inspect":
        sheet = name("-sheet.jpg")
        grid(chosen, sheet, cfg.cols)
        artifacts.append(sheet.name)
    samples = []
    for i, (time, img) in enumerate(chosen):
        path = name(f"-{i:02}.jpg")
        save(path, img)
        artifacts.append(path.name)
        samples.append(
            {"time": stamp(time), "file": path.name, "size": [img.shape[1], img.shape[0]]}
        )
    result = {
        "kind": action,
        "mode": mode,
        "sampled": len(frames),
        "selected": len(chosen),
        "samples": samples,
        "time_basis": "requested_ms",
        "roi": roi,
        "changes": changes,
        "warnings": warnings,
        "artifacts": artifacts,
    }
    if not warnings:
        commit_bytes(manifest, json.dumps(result, ensure_ascii=False).encode())
    return project(root, result, False)


def project(root, record, hit):
    names = record.pop("artifacts")
    record["images"] = [
        str(root / n) for n in (names if record["kind"] == "inspect" else names[:1])
    ]
    record["cache_hit"] = hit
    for s in record["samples"]:
        s["file"] = str(root / s["file"])
    return record
