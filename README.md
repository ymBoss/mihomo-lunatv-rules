# mihomo-lunatv-rules

每天从公开可访问的 TVBox / LunaTV 配置中提取**明确标记为影视 API、播放/解析、视频 CDN、图片/封面资源**的域名，并生成 Mihomo `domain` 规则集。规则只匹配识别出的具体主机名，不会把视频站点的整个注册域盲目加入，也不会生成 `IP-CIDR`。

> 这不是影视源或视频内容分发服务；项目只维护域名规则。公开配置可能随时失效或变更，域名收录不代表对来源或内容的背书。

## 文件

- `rules/lunatv.list`：Mihomo 可直接订阅的纯文本规则。
- `rules/sources.txt`：本轮扫描到的公开来源文件及状态。
- `rules/domains.txt`：域名、分类和发现它的来源，便于追溯。
- `sources.json`：少量人工挑选的公开种子配置、明确请求加入的手工域名；脚本还会通过 GitHub 公共 API 每日发现相关仓库中的候选配置文件。
- `scripts/update_rules.py`：采集、提取、规范化、校验及输出脚本。

规则行示例：

```text
DOMAIN,api.example.net
DOMAIN-SUFFIX,media.example-cdn.net
```

API 主机使用精确 `DOMAIN`；播放及图片资源主机使用 `DOMAIN-SUFFIX`，范围仍限于该具体主机名，不会上提到整个注册域。规则仅来自配置中可识别的 API、播放、图片字段或明确的媒体 URL；无效 URL、IP、凭据参数以及明显无关的通用平台域会被过滤。发现的新域名还要通过域名格式和 DNS 检查。

## Mihomo 订阅

在 Mihomo 配置的 `rule-providers` 中添加：

```yaml
rule-providers:
  lunatv:
    type: http
    behavior: domain
    format: text
    interval: 86400
    url: "https://raw.githubusercontent.com/ymBoss/mihomo-lunatv-rules/main/rules/lunatv.list"
    path: ./ruleset/lunatv.list
```

然后在 `rules` 中按需引用（将 `PROXY` 换成你自己的策略组名）：

```yaml
rules:
  - RULE-SET,lunatv,PROXY
```

若你 fork 了仓库，请将 URL 中的 `ymBoss` 替换为你的 GitHub 用户名。也可以直接访问 [lunatv.list](https://raw.githubusercontent.com/ymBoss/mihomo-lunatv-rules/main/rules/lunatv.list)。规则集不会修改你的本地 Mihomo 配置；请自行将上述 provider 和 `RULE-SET` 条目合并到配置中。

## 自动更新与故障保护

GitHub Actions 每天 UTC 02:17 运行一次，也可在仓库 **Actions → Update LunaTV domain rules → Run workflow** 手动触发。更新器只读取公开 GitHub 仓库中的配置文件，把它们作为数据解析，不执行下载内容；不会保存账号、密码或 token。GitHub token 仅由 Actions 运行时用于 API 限流认证，不写入输出。

候选域名必须通过语法校验和 DNS 解析；需要达到最低来源成功数及域名校验比例才会写出结果。来源过少、没有可用域名或校验失败时，脚本退出失败，已有规则文件保持不变。Actions 仅在 `rules/lunatv.list` 实际变化时提交，并同时更新来源与域名明细。运行失败时不会覆盖上次有效规则。

## 播放 CDN 覆盖说明

更新器会扫描配置中的播放线路、解析器、媒体 URL（例如 M3U8、MP4、MPD、TS）及其引用的 CDN 主机，也会提取图片/封面主机。不同 TVBox/LunaTV 配置结构差异很大；如果公开配置只给出 API/解析器、并未暴露实际播放地址，脚本不会猜测、调用站点搜索接口或把整站主域加入规则，因此该类隐藏 CDN 可能无法从静态配置中发现。欢迎通过 `sources.json` 增补稳定、公开、无凭据的配置文件。

## 本地运行

需要 Python 3.10+，不需要第三方依赖：

```bash
python scripts/update_rules.py
```

如果来源 API 或 DNS 环境暂不可用，脚本会失败关闭，已生成的 `rules/` 内容会保留。
