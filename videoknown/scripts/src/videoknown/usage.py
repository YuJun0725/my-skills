"""Token telemetry. Host logging is opt-in, limited to current thread, no content returned."""

import json
import os
import re
from pathlib import Path

from .core import check


def totals(path):
    base = None
    last = None
    active = None
    result = []
    for line in path.open("rb"):
        if not any(
            k in line[:550] for k in (b'"token_count"', b'"task_started"', b'"task_complete"')
        ):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") != "event_msg":
            continue
        p = event.get("payload", {})
        event_type = p.get("type")
        if event_type == "task_started":
            active = event.get("timestamp", "")
            base = last
        if event_type == "token_count":
            u = (p.get("info") or {}).get("total_token_usage")
            if u:
                last = {
                    k: int(u.get(k, 0))
                    for k in ("input_tokens", "cached_input_tokens", "output_tokens")
                }
        if event_type == "task_complete":
            if active and last and base is not last:
                d = {k: v - (base or {}).get(k, 0) for k, v in last.items()}
                if min(d.values()) >= 0 and d["input_tokens"] >= d["cached_input_tokens"]:
                    result.append(
                        dict(
                            started=active,
                            **d,
                            uncached_plus_output=d["input_tokens"]
                            - d["cached_input_tokens"]
                            + d["output_tokens"],
                        )
                    )
            active = None
    return result


def host_usage(limit):
    thread = os.getenv("CODEX_THREAD_ID", "")
    check(
        re.fullmatch(r"[a-fA-F0-9-]{32,40}", thread),
        "当前进程没有有效 Codex 会话标识。",
        "NO_THREAD",
    )
    root = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    files = list(root.glob(f"*/*/*/rollout-*-{thread}.jsonl"))
    check(len(files) == 1 and not files[0].is_symlink(), "当前会话没有可用的唯一日志。", "NO_LOG")
    return {
        "kind": "host_usage",
        "records": totals(files[0])[-limit:],
        "note": "本线程已完成回合的累计差值，包含其他操作，不能归因给单个视频或换算套餐费用。",
    }


def usage(store, source, limit, host):
    from .courses import locate

    check(1 <= limit <= 50, "limit 为 1..50。")
    if host:
        check(not source, "宿主计量只支持整个当前会话，不支持指定视频。")
        return host_usage(limit)
    v = store.get(locate(store, source))
    check(v, "请先 open，并提供视频别名。")
    results = store.db.execute(
        "SELECT created,details FROM runs WHERE command='brief' AND uid=? AND version=? ORDER BY id DESC LIMIT ?",
        (v.uid, v.version, limit),
    )
    return {
        "kind": "tool_usage",
        "alias": v.alias,
        "records": [dict(started=t, **json.loads(info)) for t, info in results],
        "note": "仅 brief 文本及图像尺寸估算，图像块是 32×32 像素，不能当作模型 Token。",
    }
