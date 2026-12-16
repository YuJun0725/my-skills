# 能力与回退

- 0.3 支持本地视频、公开 BV 链接和分 P。暂不支持整套课程调度、YouTube、X、自动短链展开、非语言音频理解。短链可在已获授权的浏览器里打开后使用真实 BV 地址。
- 本地优先使用 --subtitle 指定的 SRT/VTT/BCC/JSON，随后是同名字幕、内嵌文字轨。B 站匿名查询受限时可复用用户主动授权过的专用 Edge 配置。登录失效时报告 login_required，用户运行 videoknown login 自行授权。不要要求发送或复制 Cookie、密码、验证码、签名 URL，不要自动弹出登录窗口。empty、track_failed、failed 分别表示未列出轨道、已列出但取回失败、查询失败。VIDEOKNOWN_NO_BROWSER=1 禁用专用会话查询。
- partial 需查看 warnings。本地识别结果是有误差的时间片段，命令成功也可能标记为 partial。没有字幕时先看图像，判断有没有内嵌文字或讲解，按 commands.md 选方法。不要把 PPT 的 OCR 当成口述内容。无声片段以画面为主。
- 优先在线。仅在允许访问的来源上，直接定位和宿主播放器都不可用时，才给取图命令加 --temporary。共享上限 1 GB，用后清除。OCR、ASR 使用流式解码，无需落盘完整音视频。字幕、派生文字与存档图片可持久保存。
