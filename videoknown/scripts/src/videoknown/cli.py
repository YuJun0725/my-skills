"""VideoKnown command-line adapter."""

import json
import sys
from typing import Annotated

import typer
from pydantic import ValidationError

from .core import Failure
from .service import run

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
    help="VideoKnown · 本地视频和 B 站的字幕检索与分层视觉读取",
)
J = Annotated[bool, typer.Option("--json", help="输出结构化 JSON")]
R = Annotated[str, typer.Option("--range", help="起止时间，例如 00:05-00:12")]
T = Annotated[
    bool, typer.Option("--temporary", help="仅在在线失败且其他途径不可用时，允许限额内临时读取")
]
ROI = Annotated[str, typer.Option(help="裁剪矩形 x0,y0,x1,y1，归一化到 0..1")]


def show(d):
    if d["status"] == "error":
        return f"[{d['code']}] {d['message']}"
    if d.get("kind") in ("tool_usage", "host_usage"):
        rows = [d["note"]]
        for record in d["records"]:
            if d["kind"] == "tool_usage":
                rows.append(
                    "{started}  文本 {text_tokens}/{budget} ({encoding})，图片 {images} 张 / {visual_patches} 块".format(
                        **record
                    )
                )
            else:
                rows.append(
                    "{started}  输入 {input_tokens}，其中缓存 {cached_input_tokens}，输出 {output_tokens}，非缓存输入加输出 {uncached_plus_output}".format(
                        **record
                    )
                )
        return "\n".join(rows)
    if d.get("kind") == "brief":
        return d["handoff"] or d["packet"]
    if d.get("kind") == "resources":
        return "\n".join(
            [
                d["title"],
                d["origin"],
                d["description"],
                *(f"{r['location']} {r['url']}" for r in d["links"]),
                "检索建议 " + d["suggested_query"],
            ]
        )
    if d.get("kind") in ("course", "courses", "index", "matches"):
        return show_catalog(d)
    lines = [f"[{d['alias']}] {d['title']}  |  {d['duration']}  |  字幕 {d['captions']}"]
    if d.get("caption_source"):
        lines.append("来源 " + d["caption_source"])
    if "scope" in d:
        lines.append("查询范围 " + " - ".join(d["scope"]))
    if d.get("local_tracks"):
        lines.append(
            "本地识别轨 " + "，".join(f"{k} {v['lines']} 条" for k, v in d["local_tracks"].items())
        )
    if "source" in d:
        lines.append(f"{d['id']}  {d['source']}")
        lines.extend(f"{c['start_ms'] / 1000:g}s  {c['title']}" for c in d["chapters"][:10])
    if "recent" in d:
        lines.append(f"{d['image_count']} 幅图片，共 {d['image_bytes']} 字节")
        lines.extend(f"{r['utc']} UTC  {r['command']}  {r['elapsed_s']}s" for r in d["recent"])
    if "lines" in d:
        lines.extend(f"{s['start']} - {s['end']}  {s['text']}" for s in d["lines"])
        if not d["lines"]:
            lines.append("当前范围没有匹配的字幕。")
        if d["next_offset"] is not None:
            lines.append(f"继续读取 --offset {d['next_offset']}")
    if d.get("kind") in ("scan", "slides"):
        lines.append("策略 {profile}  采样间隔 {step_ms} ms  去重后 {unique} 个候选".format(**d))
        lines.append(d["manifest"])
        if d.get("next_offset") is not None:
            lines.append(f"继续读取 --offset {d['next_offset']}")
        for row in d["samples"]:
            body = row.get("ocr") or row["caption"]
            if body:
                lines.append(f"{row['time']}  {body}")
    if "images" in d:
        lines.append(f"采样 {d['sampled']}  保留 {d['selected']}  缓存命中 {d['cache_hit']}")
        lines.extend(d["images"])
        lines.append("请求时间 " + ", ".join(s["time"] for s in d["samples"]))
        if d["changes"]:
            lines.append("变化线索 " + ", ".join(c["time"] for c in d["changes"]))
    lines.extend("注意 " + w for w in d["warnings"])
    return "\n".join(lines)


def dispatch(name, source, output, **options):
    try:
        data = run(name, source, **options)
    except Failure as e:
        data = {"status": "error", "code": e.code, "message": str(e)}
    except ImportError:
        data = {
            "status": "error",
            "code": "DEPENDENCY",
            "message": "缺少运行依赖，请在项目目录运行 uv sync --all-extras。",
        }
    except (ValidationError, ValueError):
        data = {
            "status": "error",
            "code": "INVALID_DATA",
            "message": "输入、配置或上游数据不符合格式。",
        }
    except Exception as exc:  # noqa: BLE001 - redact upstream exceptions at CLI boundary
        data = {
            "status": "error",
            "code": "RUNTIME",
            "message": f"处理失败 ({type(exc).__name__})，请检查来源与工作区。",
        }
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    typer.echo(json.dumps(data, ensure_ascii=False) if output else show(data))
    if data["status"] == "error":
        raise typer.Exit(1)


@app.command("open")
def open_video(source: str, subtitle: str = "", refresh: bool = False, output: J = False):
    """登记路径或公开 BV 视频。可指定 UTF-8 SRT / VTT / BCC / JSON。"""
    dispatch("open", source, output, subtitle=subtitle, refresh=refresh)


@app.command()
def status(source: str, output: J = False):
    """查看资源、证据占用与近期操作。"""
    dispatch("status", source, output)


@app.command()
def read(
    source: str,
    interval: R = "",
    method: str = "auto",
    offset: int = 0,
    limit: int = 40,
    output: J = False,
):
    """读取相交时间片内字幕。"""
    dispatch("read", source, output, interval=interval, method=method, offset=offset, limit=limit)


@app.command()
def search(
    source: str,
    query: str,
    episodes: str = "",
    interval: R = "",
    method: str = "auto",
    offset: int = 0,
    limit: int = 20,
    output: J = False,
):
    """在视频或 cN 课程中检索，课程可用 --episodes 1-3,5。"""
    dispatch(
        "search",
        source,
        output,
        query=query,
        episodes=episodes,
        interval=interval,
        method=method,
        offset=offset,
        limit=limit,
    )


@app.command()
def overview(
    source: str,
    interval: R = "",
    mode: str = "quick",
    frames: int = 9,
    roi: ROI = "0,0,1,1",
    temporary: T = False,
    output: J = False,
):
    """生成分层总览。模式 quick / standard / thorough。"""
    dispatch(
        "overview",
        source,
        output,
        interval=interval,
        mode=mode,
        frames=frames,
        roi=roi,
        temporary=temporary,
    )


@app.command()
def inspect(
    source: str,
    times: Annotated[str, typer.Option("--times", "--time")],
    roi: ROI = "0,0,1,1",
    width: int = 1920,
    temporary: T = False,
    output: J = False,
):
    """查看一个或多个以逗号分隔的时刻，可选 ROI。"""
    dispatch("inspect", source, output, times=times, roi=roi, width=width, temporary=temporary)


@app.command()
def watch(
    source: str,
    interval: R,
    fps: float = 2,
    roi: ROI = "0,0,1,1",
    temporary: T = False,
    output: J = False,
):
    """按帧率生成短时间段有序画面，需 --range。"""
    dispatch("watch", source, output, interval=interval, fps=fps, roi=roi, temporary=temporary)


@app.command()
def login():
    "打开专用 Edge 窗口，请本人登录 B 站。成功后自动关闭。"
    from .platform_captions import login as authorize

    try:
        authorize()
    except (Failure, ImportError) as e:
        typer.echo(str(e) if isinstance(e, Failure) else "请安装 browser 可选依赖。")
        raise typer.Exit(1) from None
    typer.echo("B 站登录状态已确认。")


@app.command()
def captions(
    source: str,
    method: Annotated[str, typer.Option(help="auto / native / ocr / screen / asr")] = "auto",
    interval: R = "",
    full: bool = False,
    browser: bool = False,
    allow_asr: bool = False,
    cached: Annotated[
        bool, typer.Option(help="只读已有底部字幕样本，未采样的部分不做推断")
    ] = False,
    roi: ROI = "",
    fps: float = 1,
    language: str = "zh",
    device: str = "cpu",
    refresh: bool = False,
    offset: int = 0,
    limit: int = 20,
    output: J = False,
):
    "优先字幕，本地识别默认前 60 秒。长视频建议先 --range。ASR 需显式选用。"
    if full and interval:
        raise typer.BadParameter("--full 与 --range 不能同时使用")
    if cached and method != "ocr":
        raise typer.BadParameter("--cached 请搭配 --method ocr")
    if allow_asr and method != "auto":
        raise typer.BadParameter("--allow-asr 仅适用于 auto")
    dispatch(
        "captions",
        source,
        output,
        method=method,
        interval=interval,
        full=full,
        browser=browser,
        allow_asr=allow_asr,
        cached=cached,
        roi=roi,
        fps=fps,
        language=language,
        device=device,
        refresh=refresh,
        offset=offset,
        limit=limit,
    )


def show_catalog(data):
    kind = data["kind"]
    lines = []
    if kind == "index":
        lines.append(
            "[{alias}] 有字幕 {ready}/{total}  复用 {reused}  待处理 {pending}  失败 {failed}".format(
                **data
            )
        )
        lines.extend(f"第 {n} 集 {reason}" for n, reason in data["failures"])
    elif kind == "matches":
        lines.append("[{alias}] 匹配 {total} 条  文字轨覆盖 {indexed}/{lessons} 集".format(**data))
    elif kind == "course":
        lines.append(
            "[{alias}] {title}  {total} 集  字幕就绪 {indexed}  学完 {done}".format(**data)
        )
    else:
        lines.append(f"共 {data['total']} 个课程与播放列表")
    for item in data.get("items", []):
        if kind == "matches":
            lines.append(
                f"{item['ref']} {item['time'] or '标题'} · {item['title']}  {item['text']}"
            )
        elif kind == "courses":
            lines.append("{ref}  {title}  {count} 集".format(**item))
        else:
            lines.append("{ref}  {title}  {captions}  {progress}".format(**item))
    if data.get("next_offset") is not None:
        lines.append(f"继续读取 --offset {data['next_offset']}")
    lines.extend("注意 " + w for w in data.get("warnings", []))
    return "\n".join(lines)


@app.command()
def course(
    sources: Annotated[list[str] | None, typer.Argument()] = None,
    kind: str = "auto",
    title: str = "",
    mark: str = "",
    state: str = "done",
    limit: int = 20,
    offset: int = 0,
    output: J = False,
):
    "登记 BV、目录或列表。--kind auto/parts/season/list。course c1 查看，--mark 1-3 记录进度。"
    items = sources or []
    dispatch(
        "course",
        items[0] if items else "",
        output,
        more=items[1:],
        kind=kind,
        title=title,
        mark=mark,
        state=state,
        limit=limit,
        offset=offset,
    )


@app.command("index")
def index_course(
    source: str,
    episodes: str = "",
    limit: int = 10,
    full: bool = False,
    refresh: bool = False,
    output: J = False,
):
    "按集建立字幕索引。默认最多处理 10 个新条目。--full 继续至整套。"
    dispatch("index", source, output, episodes=episodes, limit=limit, full=full, refresh=refresh)


@app.command()
def scan(
    source: str,
    interval: R = "",
    frames: int = 9,
    profile: str = "auto",
    fps: float = 0,
    roi: ROI = "0,0,1,1",
    refresh: bool = False,
    output: J = False,
):
    "连续扫描选帧，默认全片远程低清流。--profile auto/lecture/software/product/talk/motion/general。"
    dispatch(
        "scan",
        source,
        output,
        interval=interval,
        frames=frames,
        profile=profile,
        fps=fps,
        roi=roi,
        refresh=refresh,
    )


@app.command()
def slides(
    source: str,
    interval: R = "",
    frames: int = 9,
    offset: int = 0,
    profile: str = "auto",
    fps: float = 0,
    roi: ROI = "0,0,1,1",
    ocr: bool = False,
    text_changes: bool = False,
    refresh: bool = False,
    output: J = False,
):
    "按时间分页输出课件候选。--ocr 识别当前页，--text-changes 对所有候选帧比较文字。"
    dispatch(
        "slides",
        source,
        output,
        interval=interval,
        frames=frames,
        offset=offset,
        profile=profile,
        fps=fps,
        roi=roi,
        ocr=ocr,
        text_changes=text_changes,
        refresh=refresh,
    )


@app.command()
def brief(
    source: str,
    query: str = "",
    interval: R = "",
    profile: str = "auto",
    tokens: int = 1000,
    frames: int = 6,
    patches: int = 800,
    visual: str = "quick",
    session: str = "",
    reset: bool = False,
    handoff: bool = False,
    roi: ROI = "0,0,1,1",
    output: J = False,
):
    "一次返回有上限的字幕摘录和单张总览。--visual quick/scan/none，--session 增量，--handoff 输出交接文件。"
    dispatch(
        "brief",
        source,
        output,
        query=query,
        interval=interval,
        profile=profile,
        tokens=tokens,
        frames=frames,
        patches=patches,
        visual=visual,
        session=session,
        reset=reset,
        handoff=handoff,
        roi=roi,
    )


@app.command()
def resources(source: str, output: J = False):
    "从简介与已索引的字幕提取资料链接，默认不访问链接。"
    dispatch("resources", source, output)


@app.command()
def usage(
    source: Annotated[str, typer.Argument()] = "",
    limit: int = 5,
    host: bool = False,
    output: J = False,
):
    "读 brief 输出规模。显式 --host 才读取当前 Codex 已完成回合的用量。"
    dispatch("usage", source, output, limit=limit, host=host)
