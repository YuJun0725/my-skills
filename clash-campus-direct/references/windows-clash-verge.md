# Windows 操作与浙大案例

## 识别当前网络和代理

```powershell
Get-NetIPConfiguration |
    Select-Object InterfaceAlias, InterfaceIndex, IPv4Address, IPv4DefaultGateway

Get-NetAdapter | Select-Object Name, InterfaceIndex, Status
Get-DnsClientServerAddress -AddressFamily IPv4 |
    Select-Object InterfaceAlias, InterfaceIndex, ServerAddresses
```

从连入校园网的 WLAN 或以太网取接口索引、源 IPv4 地址和 DNS。Mihomo 虚拟网卡在实测环境中名为 `Meta`，`198.18.0.0/16` 是实测配置中的 fake IP 网段。实际名称、网段及接口索引以当前机器为准。

检查 Windows 客户端对目标 URI 是否使用系统代理。`GetProxy` 返回空值或原 URI 都表示直连。

```powershell
$uri = [uri]'<用户给出的完整 URL>'
$systemProxy = [Net.WebRequest]::GetSystemWebProxy()
$systemProxy.GetProxy($uri)

Resolve-DnsName $uri.DnsSafeHost -Type A -DnsOnly
```

已有精确域名或通配符覆盖时，只诊断实际代理和 TUN 路径即可。需要添加 Windows 系统代理例外时，优先通过 Clash Verge 的自定义绕过设置添加目标主机，保留原列表。系统代理绕过后，TUN 仍可能接管连接。 [Clash Verge Rev 绕过设置](https://www.clashverge.dev/guide/bypass.html)

## 复核物理网卡使用的 DNS

TUN 的 `dns-hijack` 可能使 `Resolve-DnsName -Server` 也返回 fake IP。使用技能的只读脚本绑定物理接口和源地址，向该接口获知的校园 DNS 发出单个查询。使用本机已安装的 Python 3，从技能目录执行。参数值均取自当前环境。

```powershell
python .\scripts\probe_bound_dns.py <域名> --server <校园DNS的IPv4> --interface-index <物理接口索引> --source <物理接口IPv4>
```

脚本只读取 DNS Answer 区的 A、AAAA 和 CNAME 记录。可用 `--type AAAA` 检查 IPv6 目标记录，查询本身仍通过 IPv4 上游。空 Answer、超时和 DNS 返回错误需要分别判断。附加区可能包含权威 DNS 的 glue 记录，不能当作网页服务器地址。

若需要独立证明物理路线，在 Python 的 IPv4 TCP 套接字上同样设置 `IP_UNICAST_IF`（Winsock 选项号 `31`，接口索引用 `struct.pack('!I', index)`），绑定物理源地址后连接真实地址及原端口。HTTP 请求的 `Host` 写原域名。HTTPS 使用正常证书验证，并用 `ssl.create_default_context().wrap_socket(sock, server_hostname=domain)` 保留 SNI。切勿仅凭 IP 地址返回的默认网页判定目标站正常。

## 持久配置与内核生效

- 优先在活动订阅的「编辑规则」和「扩展配置」中保存。精确匹配使用 `DOMAIN,<主机>,DIRECT`，排在会吃掉该域名的规则及 `MATCH` 前面。已有其他站点规则的相对顺序保持原样。 [Clash Verge Rev 自定义规则](https://www.clashverge.dev/guide/rules.html)
- DNS 策略合并到原有 `dns.nameserver-policy`。可用 `'udp://<校园DNS>#<物理接口名>'` 将该域的查询发到当前校园 DNS。`#` 后的值优先匹配同名代理，确认当前配置没有同名代理组，或实测 DNS 确实经物理网卡。只有物理 DNS 成功且能访问该内网地址时，才采用该 DNS 策略。 [Mihomo DNS](https://wiki.metacubex.one/en/config/dns/)
- 若已确认需要从 TUN 路由排除目标，先确定其真 IP，再在现有排除表中追加所需的单机 CIDR。IPv4 用 `/32`，IPv6 用 `/128`。以普通系统 DNS 返回真实 IP 为目标添加该域名的 fake-IP 例外，并按当前 `fake-ip-filter-mode` 检查名单语义。通过 `Find-NetRoute -RemoteIPAddress <目标地址>` 验证最终选到物理接口。校园网和服务器地址变化后重新验证。 [Mihomo TUN](https://wiki.metacubex.one/en/config/inbound/tun/)
- Windows 文件方式。实测应用数据位于 `%APPDATA%\io.github.clash-verge-rev.clash-verge-rev`。从 `profiles.yaml` 的 `current` 找活动订阅，再用其 `option.rules` 和 `option.merge` 对应 `items` 中的文件。扩展规则列表使用 `prepend`。DNS 和 TUN 也可能受当前版本的全局覆盖或配置脚本影响，要检查生成配置。
- 服务方式运行时，`clash-verge.yaml` 是应用生成副本。用 `Get-CimInstance Win32_Process -Filter "Name='verge-mihomo.exe'"` 在本地解析运行进程的 `-f` 与 `-ext-ctl-pipe` 参数，找到实际配置和活动控制管道。实测服务配置位于 `C:\ProgramData\clash-verge-service\users\<实例>\runtime\config.yaml`，控制管道以 `verge-mihomo-production-` 开头。以进程参数为准，在本地读取授权 token 并避免输出。
- 若通过文件修改并调用本地控制器，保存原字节并验证 YAML 的实际变化限于本次目标，检测同时发生的应用写入。持久来源和生成运行配置均准备完成后，从已有控制面重载。实测命名管道支持 `PUT /configs?force=true`，请求体为 `{"path":"","payload":""}`，从活动 `-f` 文件重载。用 `GET /rules`、`GET /configs` 和 `GET /dns/query?name=<域名>&type=A` 核对匹配、TUN 和内核解析。GUI 和不同版本可能重新生成文件，验证重载后的结果。 [Mihomo API](https://wiki.metacubex.one/en/api/)

## 用正常访问路径验证

1. 保持 TUN 开启。用浏览器或遵循同一路径的 HTTP 客户端访问原始 URL，检查标题、正文或预期登录跳转。用请求级别的代理参数区分显式直连测试、当前系统代理和 Clash 本地代理，避免把强制绑卡的测试当作日常访问已恢复。
2. 有跳转时确认其目的地和状态，测试到预期公开页面或登录页即可。浏览器自动升级 HTTPS 时核对原链接协议。HTTP 成功且 HTTPS 端口拒绝连接的站点直接给用户 HTTP 链接。
3. 用现有的 Clash 代理端口验证一个原来走代理的站点。例如现有策略可访问 Google 时，`https://www.google.com/generate_204` 应返回 `204`。同时复查相关的旧例外。报告已验证的页面及适用网络。

## 浙大配置记录

- [财务查询](https://cwcx.zju.edu.cn/WFManager/homesso.jsp) 初次遇到的是校内外 DNS 差异。公网地址 `210.32.15.82` 超时，物理网卡的 DNS `192.168.3.1` 当时返回内网地址 `10.10.10.114`。当时用精确直连、系统代理绕过、校内 DNS、fake-IP 例外和 `10.10.10.114/32` TUN 路由排除，实测到达浙大统一身份认证登录页。
- [机械工程学院](http://me.zju.edu.cn/) 后来在另一校园网络上验证。物理 WLAN 的 `10.10.0.21` 和 `10.10.2.21` 返回 `10.203.4.76`。现有系统代理通配符已覆盖该网站，仅加精确 `DIRECT` 规则及绑定 WLAN 的域名 DNS 策略。保留该站的 fake IP，没有增加 IP 路由排除。TUN 开启时首页和中文站返回 `200`，链接使用 HTTP，校园地址的 HTTPS 端口拒绝连接。同次验证财务页仍可跳到登录页，原代理仍返回 Google 的 `204`。

这些地址用于解释曾经的诊断结果，配置时从当前校园网重新测量。
