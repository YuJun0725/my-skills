# 阅读操作

以下假设已设置 $vk，并将 open 返回的 alias 放入 $v。每个命令后可加 --json。不要把整份 JSON 或全部帧送入上下文。优先用紧凑输出。

    & $vk status $v
    & $vk read $v --method native --range 02:00-04:15 --limit 20
    & $vk search $v '参数' --method native --offset 0
    & $vk overview $v --mode quick --frames 9
    & $vk overview $v --range 03:00-03:30 --mode standard
    & $vk inspect $v --times '03:05,03:09' --roi '0.3,0.2,0.9,0.8'
    & $vk watch $v --range 03:03-03:08 --fps 3

时间使用播放时间，支持秒、MM:SS、HH:MM:SS 及毫秒。先检查时长。ROI 依次为归一化左、上、右、下。inspect 每次最多 8 个时刻，--width 限长边 160..3840。总览 1..24 张，quick 均匀采样，standard 或 thorough 分别尝试 3 倍、6 倍候选，可能耗费较多流量，优先在小窗口使用。watch 每次最多 30 秒且默认最多 30 张，返回有序图片，不含音轨。

图表和软件参数先用完整画面定位，随后裁剪。动作检查需看变化前后，不能仅凭终态推断。大段静默也应查看画面。字幕搜索按同一条内的所有词匹配，中文短词可用。关键词未命中时换同义词或直接查看附近时间。read 与 search 用 next_offset 翻页。

## 局部校核示例

以下命令按需选用。将时间替换为疑点所在的窗口，限制在片长之内。先读前后文，搜索无结果时检查查询词和时间范围，不据此推断整条字幕缺失。

    & $vk read $v --method native --range 06:49-06:57
    & $vk status $v --json

若独立字幕提到“定位状态”，但正在谈账号订阅，先用 read 查询相同区间已有的 ocr、cached 或 asr 记录，检查是否覆盖疑点。已有清晰的画面证据就停止。缺证据时，可在以下动作中选择最合适的一项。

| 要核对的内容 | PowerShell 示例 |
|---|---|
| 画面下方一行字 | `& $vk inspect $v --time 06:53 --roi '0,0.79,1,0.98'` |
| 连续几句硬字幕 | `& $vk captions $v --method ocr --range 06:49-06:57 --fps 2` |
| PPT、公式或界面文字 | `& $vk captions $v --method screen --range 01:32-01:33 --roi '0.43,0,1,1'` |
| 已存的底部字幕截图 | `& $vk captions $v --method ocr --cached --range 06:49-06:57` |
| 仅凭文字和画面无法核实的口述 | `& $vk captions $v --method asr --range 06:49-06:57 --language zh` |

画面明确写着“订阅状态”时，可按画面解释并标出来源。对会改变结论的数值、单位或否定词，即使字幕很通顺也要回看。画面恰好过渡或字幕错位时才逐步向两侧扩展。存在疑点时不根据机器识别的票数决定原意。

## 路径选择

open、read、search 可复用已授权的专用 Edge 会话。已有独立字幕时无需 --browser 重新抓取。标记 bili:auto 的轨道由平台自动生成。read 和 search 不会启动本地模型。遇到无轨、登录受限或请求失败时，结合 limits.md 选择后续动作。

`captions` 的 auto 模式无轨时会启动 OCR。不要用它探测字幕是否存在。无硬字幕、确需讲解的课堂片段可以直接用 --method asr，语言可选 zh、en 或 auto。未指定范围的本地识别默认从前 60 秒开始。校核时总是传 --range。用户明确要求完整提取时才考虑 --full。--cached 读取之前存档的底部截图，生成的 cached 轨只覆盖抽样点。不要把画面识别出的幻灯片文字当作讲者原话。
