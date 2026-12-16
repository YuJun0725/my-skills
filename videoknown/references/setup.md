# VideoKnown 0.5.0 安装与使用

仓库版包含 Skill 和 Python 源码。复制整个 videoknown 目录到 Codex 的技能目录，或按仓库说明建立链接。Windows x64 需要 uv、原生 CPython 3.12、FFmpeg 和 ffprobe。将两个媒体工具放入 PATH 或本技能根目录下的 tools 文件夹。

在 PowerShell 中进入含有本技能 SKILL.md 的 videoknown 目录，然后运行以下命令。

    $skillDir = (Get-Location).Path
    Push-Location .\scripts
    uv sync --locked --python 3.12 --extra network
    Pop-Location
    $vk = Join-Path $skillDir 'scripts\.venv\Scripts\videoknown.exe'
    & $vk --help

仅处理本地文件时可省略 network。需要登录字幕、OCR 或语音识别时，可在 scripts 目录将同步命令改成以下命令，使用全部可选依赖。

    uv sync --locked --python 3.12 --all-extras

以下命令也在 scripts 目录按需运行，分词词表和多语言 Whisper Base 权重会分别下载并保存在本机。

    .\.venv\Scripts\python.exe tools\install-tokenizer.py
    .\.venv\Scripts\python.exe tools\install-asr.py

B 站需要登录才能获取字幕时，由用户执行以下命令，在专用 Edge 窗口自行登录。授权信息由浏览器保存在本机用户配置目录，不要上传浏览器资料。

    & $vk login

默认数据根为 videoknown 目录。建议在首次运行、安装模型前设置持久的 VIDEOKNOWN_HOME 指向独立数据目录，避免重装 Skill 影响缓存。设置后 data、models 和 tools 都相对该目录解析。已有独立安装的用户可设置 VIDEOKNOWN_PROJECT 指向含 .venv 和 pyproject.toml 的原项目路径。

新会话中输入「$videoknown 结合字幕和画面总结这个视频，并给出关键时间点」并附上本地视频路径或 B 站 BV 链接。更多用法见[常用命令](commands.md)和[课程与预算](p0.md)。
