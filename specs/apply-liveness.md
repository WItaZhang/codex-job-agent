# 开浏览器前先看岗位还在不在

投递批次常常要等到打开浏览器、投递 agent 读完页面才发现岗位已经下架：`apply_attempts` 里 `expired` 共 112 次，11-02 一天 46 次，每次都花一个浏览器会话和一次模型调用。本规格在投递批次为一个岗位启动浏览器之前，加一次便宜的确定性检查：明确关闭的岗位直接记成已下架，不开浏览器；判断不了的照常投（fail open）。检查失误宁可漏判，不能把还开着的岗位记成下架。

只管投递批次（`start_applying`）里每个岗位开投之前这一步。接着做（`resume_applying`，岗位已经在网站上走到门槛）和单独的填表清单（`start_form_fill`）不检查。不改意图、label、打分和选岗。

## 1. 结论

每个岗位的检查得出三种结论之一，附一个由代码写的证据码（不含页面原文）：

| 结论 | 后果 |
|---|---|
| `closed`（已下架） | 不开浏览器、不启动投递 agent 或填表 agent；记一次结果 `failed`、原因 `expired`，和投递 agent 报 `RESULT:EXPIRED` 完全一样（spec §9 允许的失败「岗位已下架」） |
| `open`（还开着） | 照常投 |
| `unknown`（判断不了） | 照常投 |

已下架的那一行备注是 `expired; 开投前检查：岗位已下架（<证据码>），没有打开浏览器`。尝试记录的 `via`、`mode`、批次和步骤照这个岗位原来要走的路线写，没有填表运行编号。

检查本身抛出任何异常都算 `unknown`。

## 2. 检查顺序

按岗位来源和链接，只走下面一条路：

1. **招聘看板来的岗位**（来源 `greenhouse`、`lever`、`ashby`）：用和抓取同一个公开接口（`discovery.fetch_board`）现拉一次这个看板的完整列表，同一步里每个看板只拉一次。列表里有这个岗位 → `open`（`board_list`）；没有 → `closed`（`board_list`）。拉取失败时退回第 2 条。
2. **看板快照**（来源 `avature`，或第 1 条拉取失败）：这个看板最近一次成功抓取的快照（`board_snapshots`）不含这个岗位，而更早的某次快照含过它 → `closed`（`board_snapshot`）；否则 `unknown`。从没进过任何快照的岗位不算下架。
3. **其他来源**：要看的链接是 `attributes.application_url`，没有就用岗位的 `url`。
   - 链接的主机是 `skip_hosts` 里的网站或它的子域（默认 LinkedIn、Indeed）→ 不请求，`unknown`（`skipped_host`）。所以 LinkedIn、Indeed 的岗位只在 `application_url` 指向雇主网站时才被检查。
   - 没有 http(s) 链接 → `unknown`（`no_url`）。
   - Workday 链接（`*.myworkdayjobs.com`、`*.myworkdaysite.com` 上的 `/job/...` 岗位页）：请求 Workday 页面自己调用的公开接口 `/wday/cxs/<tenant>/<site>/job/...`。404 → `closed`（`workday_404`）；200 → `open`（`workday_200`）；其他 → `unknown`。Workday 的岗位页是脚本渲染的，页面本身对已下架的岗位也回 200，看不出来。
   - 其余链接：GET，跟随重定向，按顺序看：
     1. 最终状态码在 `closed_statuses`（默认 404、410）→ `closed`（`http_<状态码>`）；
     2. 发生了重定向，且最终地址的查询参数里有 `closed_query_keys` 里的键（默认 `error`，Greenhouse 下架岗位跳到 `?error=true`）→ `closed`（`redirect_<键>`）；
     3. 发生了重定向，且最终地址是原地址在同一主机上的上级路径（例如岗位页跳回招聘首页）→ `closed`（`redirect_parent`）；
     4. 2xx 的 HTML 或纯文本页面，去掉脚本和样式后的可见文字里出现 `closed_phrases` 里的短语（不分大小写，空白和弯引号先规范化）→ `closed`（`phrase`）；
     5. 其余 2xx → `unknown`（`no_signal`）；其余状态码 → `unknown`（`http_<状态码>`）；网络错误、超时 → `unknown`（`network_error`）。

可见文字只读前 `max_body_bytes` 字节。只看可见文字，是因为单页应用把各种提示语（包括「has expired」「job not found」）的翻译表放在脚本里，原始 HTML 里出现不代表页面这么说。

## 3. 请求方式

- 只读 GET，不登录、不带浏览器的 cookie、不填表；每个岗位用新的 HTTP 客户端，不把上一个网站设的 cookie 带过去。User-Agent 是配置里的通用浏览器字符串。
- 两次请求之间至少隔 `request_delay_seconds`；单次请求超时 `timeout_seconds`。
- 只在 `execution_mode: legacy` 下请求；本地模式（`local_only`）一律 `unknown`，不联网。
- 不经过联网经历的站点闸门（`network_experience.Guard`）：检查是一次只读 GET，记进闸门会占住站点的进行中标记，紧接着的投递会被判成 `network_paused`。
- 岗位页面是不可信输入，只用来做上面这些确定性比较，从不交给模型，也不写进备注。

## 4. 配置

`apply.liveness`（`configs/default.yaml`）：`enabled`、`timeout_seconds`、`request_delay_seconds`、`max_body_bytes`、`user_agent`、`skip_hosts`、`closed_statuses`、`closed_query_keys`、`closed_phrases`。`enabled: false` 时不检查，岗位照常投。旧的工作区配置里没有这一节时用代码里同样的默认值。

## 5. 验证

- 合成测试：快照判下架、404 判下架、重定向带 `error` 判下架、正文短语判下架、脚本里的短语不算、网络错误和超时判不了、LinkedIn 链接不请求、Workday 接口 404 判下架；投递批次里判下架的岗位不启动投递 agent，记成 `failed`/`expired`，其余岗位照常投。
- 真实只读验证：对数据库里最近 40 个 `expired` 的岗位和最近 40 个已投的岗位各跑一遍，报告判下架的比例，并逐条抽查已投里判下架的岗位。
