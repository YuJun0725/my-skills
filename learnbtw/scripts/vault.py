"""Small local Markdown catalog for learnbtw. No third-party dependencies."""
import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote, unquote

SKILL = Path(__file__).resolve().parents[1]
AREAS = ("领域知识", "项目档案", "学习地图")
START, END = "<!-- learnbtw:start -->", "<!-- learnbtw:end -->"
HOME = "首页.md"
LOG = "学习日志.md"
INDEX = ".learnbtw/index.json"
INTRO = """# 我的知识库

从项目里遇到的问题出发，记下当时的选择和下次可以复用的判断。

[按时间回顾](学习日志.md) · [浏览全部笔记](目录.md)

"""
LINK = re.compile(r'!?\[[^\]\n]*\]\(([^)\n]+)\)')


def read(path):
    return path.read_bytes().decode("utf-8-sig")


def put(root, name, value):
    dest = root / name
    if not dest.resolve().is_relative_to(root) or dest.is_symlink():
        raise ValueError(f"拒绝越界写入 {dest}")
    if dest.exists() and read(dest) == value:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
        tmp.write(value.encode("utf-8"))
    try:
        os.replace(tmp.name, dest)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def replace_block(old, block):
    if old.count(START) != 1 or old.count(END) != 1 or old.index(START) > old.index(END):
        raise ValueError("自动导航标记缺失或重复，已保留原文。请先检查首页和目录。")
    return old.split(START)[0] + START + "\n" + block.rstrip() + "\n" + END + old.split(END)[1]


def describe(path):
    raw = read(path).replace("\r\n", "\n")
    head, body = "", raw
    if raw.startswith("---\n") and "\n---\n" in raw:
        head, body = raw[4:].split("\n---\n", 1)
    heading = re.search(r"^#\s+(.+)$", body, re.M)
    keys = " ".join(re.findall(r"^(?:aliases|tags|domain|keywords):[ \t]*(.+)$", head, re.M))
    day = re.search(r"""^updated:\s*['"]?(\d{4}-\d\d-\d\d)""", head, re.M)
    return dict(title=heading[1].strip() if heading else path.stem, keys=keys,
                date=day[1] if day else "", tasks=re.findall(r"^- \[ \] (.+)$", body, re.M))


def catalog(root):
    cache = root / INDEX
    data = {}
    if cache.is_file():
        try:
            data = json.loads(read(cache))
        except (ValueError, UnicodeError):
            pass
    result = {}
    for area in AREAS:
        for path in sorted((root / area).rglob("*.md")):
            if not path.is_file() or not path.resolve().is_relative_to(root):
                continue
            key = path.relative_to(root).as_posix()
            stat = path.stat()
            stamp = [stat.st_mtime_ns, stat.st_size]
            item = data.get(key) if isinstance(data, dict) else None
            if not isinstance(item, dict) or item.get("stamp") != stamp:
                item = dict(stamp=stamp, **describe(path))
            result[key] = item
    return result


def label(s):
    return s.replace("[", "［").replace("]", "］")


def link(key, item):
    target = re.sub(r"[\s%#()?<>]", lambda m: quote(m[0]), key)
    return "[" + label(item["title"]) + "](" + target + ")"


def recent(items, area):
    keys = [k for k in items if k.startswith(area + "/")]
    return sorted(keys, key=lambda k: (items[k]["date"], items[k]["stamp"][0]), reverse=True)


def navigation(items):
    notes, projects, maps = [recent(items, a) for a in AREAS]
    pending = []
    for k in maps:
        for task in items[k]["tasks"]:
            task = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", task)
            pending.append("- " + label(task) + " · " + link(k, items[k]))
    def listing(keys, fallback):
        return "\n".join("- " + link(k, items[k]) for k in keys) or fallback
    home = "\n\n".join([
        "## 最近学到的", listing(notes[:6], "在项目中试试 `$learnbtw 为什么这里要这样设计？`"),
        "## 下次可以接着想", "\n".join(pending[:5]) or "学习地图里的待解问题会出现在这里。",
        "## 学习地图", listing(maps, "第一次学习一个领域时，会建立它的地图。"),
        "## 最近的项目", listing(projects[:5], "项目复盘和设计决策会按项目归档。")])
    contents = []
    for area in AREAS:
        current = None
        for key in sorted(recent(items, area)):
            group = key.rsplit("/", 1)[0]
            if group != current:
                contents.append("\n## " + group.replace("/", " · ") + "\n")
                current = group
            contents.append("- " + link(key, items[key]))
    return home, "\n".join(contents).strip() or "还没有笔记。保存后会按领域和项目列在这里。"


def refresh(root, init=False):
    if init:
        for folder in (*AREAS, "附件/图片", "附件/交互演示"):
            if not (root / folder).resolve().is_relative_to(root):
                raise ValueError("目录指向库外")
            (root / folder).mkdir(parents=True, exist_ok=True)
        if not (root / LOG).exists():
            put(root, LOG, "# 学习日志\n\n[回到首页](首页.md) · [浏览全部笔记](目录.md)\n")
    items = catalog(root)
    blocks = navigation(items)
    updates = {}
    for (name, intro), block in zip([(HOME, INTRO), ("目录.md", "# 全部笔记\n\n[回到首页](首页.md)\n\n")], blocks):
        src = root / name
        old = intro + START + "\n" + END + "\n" if init and not src.exists() else read(src)
        updates[name] = replace_block(old, block)
    for name, value in updates.items():
        put(root, name, value)
    put(root, INDEX, json.dumps(items, ensure_ascii=False, indent=1) + "\n")
    print(f"已更新导航，共 {len(items)} 篇笔记、项目和地图。")


def check(root, names):
    errors = []
    for name in names:
        path = root / name
        if not path.resolve().is_relative_to(root) or not path.is_file():
            errors.append(str(name))
            continue
        body = re.sub(r"^```.*?^```.*?$", "", read(path), flags=re.S | re.M)
        for target in LINK.findall(body):
            part = target.split("#")[0].split("?")[0].strip("<>")
            if not part or re.match(r"^[a-zA-Z][\w+.-]*:|^//", part):
                continue
            dest = (path.parent / unquote(part)).resolve()
            if not dest.is_relative_to(root) or not dest.exists():
                errors.append(f"{name} → {part}")
    if errors:
        raise ValueError("请检查本地链接或文件\n" + "\n".join(errors))
    print(f"本地 Markdown 链接检查通过，共 {len(names)} 份文件。")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--root", type=Path, help="Override configured vault for this run only")
    p.add_argument("command", choices=("init", "refresh", "find", "check"))
    p.add_argument("words", nargs="*")
    args = p.parse_args()
    config = SKILL / "config.json"
    if not args.root and not config.is_file():
        p.error("请将 config.example.json 复制为 config.json 并填写知识库绝对路径，或指定 --root")
    root = args.root or Path(json.loads(read(config))["vault"])
    if not root.is_absolute() or root.parent == root:
        raise ValueError("请使用知识库目录的绝对路径")
    root = root.resolve()
    print(f"知识库 {root}")
    if args.command == "init":
        refresh(root, True)
        return
    if not (root / HOME).is_file():
        raise ValueError("找不到首页，请检查知识库路径和磁盘连接")
    if args.command == "refresh":
        refresh(root)
    elif args.command == "check":
        names = args.words or [HOME, LOG, "目录.md", *catalog(root)]
        check(root, names)
    else:
        matches = []
        for k, item in catalog(root).items():
            hay = (k + " " + item["title"] + " " + item["keys"]).casefold()
            score = sum(word.casefold() in hay for word in args.words)
            if score or not args.words:
                matches.append((score, item["stamp"][0], k, item["title"]))
        for _, _, k, title in sorted(matches, reverse=True)[:15]:
            print(f"{k}  {title}")
        if not matches:
            print("索引未命中。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as e:
        sys.exit(str(e))
