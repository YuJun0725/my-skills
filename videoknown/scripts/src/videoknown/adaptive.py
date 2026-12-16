"""Bounded visual analysis. Sampling and display counts are separate."""

import itertools
import math
import re
from dataclasses import dataclass

import cv2
import numpy as np

from .core import check

PROFILES = ("auto", "lecture", "software", "product", "talk", "motion", "general")
PRESETS = {
    # Threshold for a stable-state transition; maximum selected per 60s.
    "lecture": (0.082, 18),
    "software": (0.058, 22),
    "product": (0.14, 14),
    "talk": (0.225, 5),
    "motion": (0.165, 20),
    "general": (0.13, 12),
}
CUES = re.compile(
    r"看这里|如图|这张图|请看|如上|注意看|公式|配置|演示|图表|关键帧|示范|参数|如画面|如屏幕|如右图|点击|界面|展示|效果|as shown|look at",
    re.IGNORECASE,
)


def intent(title, requested):
    check(requested in PROFILES, "profile 可选 " + ", ".join(PROFILES))
    if requested != "auto":
        return requested
    for key, pattern in [
        ("lecture", r"课程|课堂|大学|第.{1,4}[讲课]|高数|NJU|lecture|[Pp][Pp][Tt]"),
        ("software", r"教程|安装|软件|代码|skills?|操作演示|coding|编程|实操"),
        ("product", r"评测|产品|开箱|硬件|实物|量产|相框|测评"),
        ("motion", r"比赛|运动|动作|舞蹈|动画演示|机械运动"),
        ("talk", r"聊天|访谈|播客|个人观点|随谈|深感|随便聊|podcast"),
    ]:
        if re.search(pattern, title, re.IGNORECASE):
            return key
    return "general"


def fingerprint(gray):
    # Remove DC; compare light and dark flat frames by intensity as well.
    a = cv2.dct(cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32))[
        :8, :8
    ].ravel()[1:]
    return int.from_bytes(np.packbits(a > np.median(a)).tobytes(), "big")


def tiles(x):
    return x.reshape(9, 12, 16, 12).mean(axis=(1, 3))


@dataclass
class Feature:
    small: np.ndarray
    gray: np.ndarray
    mean: np.ndarray
    var: np.ndarray
    sharp: float
    phash: int
    edge: float


def describe(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, (192, 108), interpolation=cv2.INTER_AREA)
    plane = small.astype(np.float32)
    mean = tiles(plane)
    return Feature(
        small,
        plane,
        mean,
        np.maximum(0, tiles(plane**2) - mean**2),
        float(cv2.Laplacian(small, cv2.CV_32F).var()),
        fingerprint(small),
        float(np.mean(cv2.Canny(small, 55, 150) > 0)),
    )


def compare(u, v, weights):
    # Local SSIM on 12x12 blocks. Persistent motion gets a lower weight.
    cov = tiles(u.gray * v.gray) - u.mean * v.mean
    ssim = (
        (2 * u.mean * v.mean + 6.5025)
        * (2 * cov + 58.5225)
        / ((u.mean**2 + v.mean**2 + 6.5025) * (u.var + v.var + 58.5225))
    )
    changes = np.clip(1 - ssim, 0, 1) * weights
    diff = tiles(cv2.absdiff(u.small, v.small).astype(np.float32)) / 255
    # Preserve small high-contrast value changes that global SSIM can miss.
    local = 0.68 * changes + 0.32 * np.minimum(diff * 4, 1) * weights
    y, x = np.unravel_index(local.argmax(), local.shape)
    region = [
        round(max(0, (int(x) - 1) / 16), 3),
        round(max(0, (int(y) - 1) / 9), 3),
        round(min(1, (int(x) + 2) / 16), 3),
        round(min(1, (int(y) + 2) / 9), 3),
    ]
    global_score = float(changes.mean() + 0.55 * np.mean(diff * weights))
    peak = float(local.max())
    return global_score, peak, region


def auto_profile(features, base):
    if len(features) < 3:
        return base
    movement = np.array(
        [np.mean(cv2.absdiff(x.small, y.small)) for x, y in itertools.pairwise(features)]
    )
    edges = np.median([x.edge for x in features])
    if np.median(movement) > 24:
        return "motion"
    if edges > 0.085 and np.median(movement) < 4:
        return "lecture" if base != "software" else base
    if base == "general" and np.percentile(movement, 85) < 9 and edges < 0.065:
        return "talk"
    return base


def weights_for(features, profile, slides):
    weights = np.ones((9, 16), dtype=np.float32)
    if len(features) > 4:
        rate = np.mean(
            [tiles(cv2.absdiff(x.small, y.small)) > 10 for x, y in itertools.pairwise(features)],
            axis=0,
        )
        active = rate > 0.50
        if 0 < active.mean() < 0.58:
            weights[active] = 0.16 if slides else 0.32
    if profile in ("talk", "product", "general") and not slides:
        weights[-2:] *= 0.38
    return weights


def representative(features, start, end, slides):
    # Prefer the last clear stable frame in a run; reduce likelihood of a blended transition.
    candidates = range(start, end)

    def score(i):
        neighbors = [x for x in [i - 1, i + 1] if start <= x < end]
        drift = min(
            (float(cv2.absdiff(features[i].small, features[x].small).mean()) for x in neighbors),
            default=0,
        )
        return (
            math.log1p(features[i].sharp)
            - drift * 0.055
            + (0.55 if slides else 0.14) * (i - start) / max(1, end - start - 1)
        )

    return max(candidates, key=score)


def candidates(frames, requested, base, slides=False):
    features = [describe(im) for _, im in frames]
    profile = auto_profile(features, base) if requested == "auto" else base
    weights = weights_for(features, profile, slides)
    threshold, cap = PRESETS[profile]
    edges = [(0, 0.0, [0, 0, 1, 1], "start")]
    ref = 0
    for i in range(1, len(features)):
        global_change, local, roi = compare(features[ref], features[i], weights)
        sensitivity = 0.24 if profile == "software" else 0.16 if profile == "lecture" else 0.07
        measure = global_change + local * sensitivity
        if measure >= threshold or (profile == "software" and local > 0.32):
            edges.append((i, measure, roi, "scene" if global_change > 0.08 else "region"))
            ref = i
    # Static speech can still contain one meaningful prop or cut. Place
    # fallback anchors in quiet spans before ranking the transient changes.
    if profile == "talk" and len(frames) > 8 and len(edges) > 1:
        for t in (0, len(frames) // 2, len(frames) - 1):
            if not any(abs(t - i[0]) < len(frames) // 8 for i in edges):
                edges.append((t, 0.0, [0, 0, 1, 1], "anchor"))
        edges.sort(key=lambda x: x[0])
    records = []
    for j, (start, change, roi, reason) in enumerate(edges):
        end = edges[j + 1][0] if j + 1 < len(edges) else len(frames)
        best = representative(features, start, end, slides)
        if profile == "talk" and end - start >= 7:
            # Prefer an exemplar of the speaker rather than the motion at a boundary.
            best = representative(
                features, start + (end - start) // 3, end - (end - start) // 4, False
            )
        f = features[best]
        t, img = frames[best]
        score = min(change, 0.60) + 0.07 * min(1, (end - start) / 3) + 0.018 * math.log1p(f.sharp)
        # Avoid using a single return-to-background frame as a substitute for a short event.
        if end - start >= 2:
            score += 0.07
        if (
            end - start == 1
            and 0 < start < len(features) - 1
            and f.sharp < 0.45 * min(features[start - 1].sharp, features[start + 1].sharp)
        ):
            score *= 0.2
        records.append(
            {
                "t": t,
                "begin": frames[start][0],
                "last": frames[end - 1][0],
                "phash": f.phash,
                "mean": round(float(f.mean.mean()), 1),
                "score": round(score, 4),
                "reason": reason,
                "roi": roi,
                "change": round(change, 4),
                "sharp": round(f.sharp, 2),
                "profile": profile,
                "image": img,
            }
        )
    return records, profile, cap


def similar(a, b):
    if a.get("text_key") and b.get("text_key") and a["text_key"] != b["text_key"]:
        return False
    return (a["phash"] ^ b["phash"]).bit_count() <= 5 and abs(a["mean"] - b["mean"]) < 5


def deduplicate(rows):
    """Select a representative of a repeated state across non-adjacent times."""
    result = []
    for row in rows:
        duplicate = None
        for i, old in enumerate(result):
            if similar(old, row):
                if (old.get("reason") == "region" or row.get("reason") == "region") and old.get(
                    "signature"
                ) != row.get("signature"):
                    # Changed localized detail can have the same global pHash.
                    continue
                duplicate = i
                break
        if duplicate is None:
            result.append(row)
        elif (
            row["profile"] == "talk"
            and row["reason"] == "anchor"
            and row["t"] - result[duplicate]["t"] >= 20000
        ):
            if not any(row["t"] - prev["t"] < 15000 for prev in result[-3:]):
                result.append(row)
        elif row["sharp"] > result[duplicate]["sharp"] * 1.25:
            result[duplicate] = row
    return sorted(result, key=lambda r: r["t"])


def shortlist(rows, k, a, b):
    if len(rows) <= k:
        return rows
    picked = {}

    def add(x):
        picked[x["t"]] = x

    # Stratified anchor points plus high-change, visually diverse scenes.
    windows = max(1, (k + 1) // 2)
    for i in range(windows):
        lo = a + (b - a) * i / windows
        hi = a + (b - a) * (i + 1) / windows
        group = [r for r in rows if lo <= r["t"] < hi]
        if group:
            center = (lo + hi) / 2
            add(max(group, key=lambda x: x["score"] - 0.28 * abs(x["t"] - center) / (hi - lo)))
    while len(picked) < k:
        left = [r for r in rows if r["t"] not in picked]
        if not left:
            break

        def quality(x):
            gap = min((abs(x["t"] - t) for t in picked), default=b - a)
            distance = min(
                ((x["phash"] ^ y["phash"]).bit_count() for y in picked.values()), default=32
            )
            return x["score"] + 0.30 * min(1, gap * k / (b - a)) + 0.20 * min(1, distance / 24)

        gap_min = (b - a) / (k * 2.5)
        spaced = [x for x in left if all(abs(x["t"] - t) >= gap_min for t in picked)]
        if not spaced and all(x["profile"] == "talk" for x in left):
            break
        add(max(spaced or left, key=quality))
    return sorted(picked.values(), key=lambda x: x["t"])
