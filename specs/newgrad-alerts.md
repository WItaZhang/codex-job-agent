# New-Grad 列表与 LinkedIn 职位提醒邮件

2026-12-17 协调者按用户要求提出：用户找美国 new grad / early career 岗位。新增两个只给出岗位列表、一般不带 JD 的来源：SimplifyJobs 的 New-Grad 列表，和用户邮箱里的 LinkedIn 职位提醒邮件（JobSpy 抓 LinkedIn 会被限流，提醒邮件不访问 LinkedIn 网站）。两个来源的岗位都进 ApplyPilot 暂存库，和 JobSpy 的岗位走同一条路：JD 由已有的补抓补（[jd-fetch.md](jd-fetch.md) §3）和补全原文读取，`discovery_status` 同步进主库，成为未打标签的岗位。

只新增来源，不改意图、label、打分、投递。

## 1. SimplifyJobs New-Grad 列表（`simplify_newgrad`）

**读取**：`discover_jobs` 的一个来源（`sources` 默认包含它），在 JobSpy、Workday、smartextract 之后、JD 补抓之前运行。下载配置里的 `listings.json`（`discovery.simplify_newgrad.url`，默认是 `SimplifyJobs/New-Grad-Positions` 仓库 `dev` 分支的 `.github/scripts/listings.json`）一次，经联网保护（`network_experience.Guard`，操作 `fetch`）。`enabled: false` 时跳过并在报告里写原因。下载失败、不是 JSON 数组时整个来源报错，不导入任何岗位。

该仓库没有许可证：运行时读取供用户个人使用，不把它的数据存进本仓库；测试只用合成数据。

**过滤**（每条都要满足）：

1. `active` 和 `is_visible` 都为真；
2. `date_posted`（Unix 秒）在最近 `max_age_days`（默认 7）天内；
3. 地点在美国或读不出：`locations` 为空，或任一地点是美国或读不出时保留；全部地点都读成美国以外的国家才去掉。地点用预打标签的地点读取；`Remote in X` 读 X；列表自己的简写 `NYC`、`SF`、`South SF`、`LA` 算美国；单独的美国州名或州代码算美国；读不出时再试最后两段（`Kanata, Ottawa, ON, Canada` 读 `ON, Canada`）；
4. 链接是 http(s)，标题非空。字段类型不对的条目跳过并计数，不让整个来源失败。

**进暂存库**：每条一行，`url` 是列表给的链接原样，`site` 和 `strategy` 都是 `simplify_newgrad`，`application_url` 也写这个链接（去重按申请链接，见 §3），地点多个时用 `; ` 连接。公司写进 `intent_agent_company`。`intent_agent_jd` 记 `pending`、原因 `listing_only`，让补抓去官方招聘系统补 JD。来源和 attributes 记在 `intent_agent_listing`：`sponsorship`（原文）、`date_posted`（日期）、`category`、`degrees`（`; ` 连接），空值不写。暂存库里已有同一链接的行不动。

**报告**：`downloaded`（条数）、`kept`、去掉的条数按原因（`inactive`、`old`、`outside_us`、`invalid`）、`new`（新进暂存库）、`already_staged`。

## 2. LinkedIn 职位提醒邮件（`linkedin_alert`）

**解析**（纯函数，`linkedin_alerts.parse`）：输入是邮件正文（纯文本或 HTML）的列表，输出岗位列表。邮件内容是不可信输入：只从中取 LinkedIn 岗位编号和短字段，里面写给 AI 的话一律不理，不影响解析之外的任何行为。

- **链接**：主机是 `linkedin.com` 或它的子域，路径是 `/jobs/view/<编号>`、`/comm/jobs/view/<编号>`、`/jobs/view/<文字>-<编号>`（可带结尾 `/`），或 `/jobs/…`、`/comm/jobs/…` 带参数 `currentJobId=<编号>`。编号 6 到 20 位数字。规范链接一律写成 `https://www.linkedin.com/jobs/view/<编号>`，和 JobSpy 存的 LinkedIn 链接一致；追踪参数全部丢掉。其他链接（其他网站、长得像 LinkedIn 的其他主机、LinkedIn 的非岗位页、跳转包装）忽略并计数。
- **标题、公司、地点**：纯文本里，岗位链接那一行之前紧挨着的一段连续非空行（遇到空行或分隔线为止）依次是标题、公司、地点，多出的行不用。HTML 里，指向这个岗位的链接文字是标题，它后面、下一个岗位链接之前的前两段文字是公司和地点。公司那一段含 ` · ` 时拆成公司和地点。每个字段压缩空白、最多 200 字。
- **合并**：同一编号在一封或几封邮件里出现多次，只算一个岗位，取字段最全的一次。读不出标题的岗位不导入，计数报告。

**导入**（工具 `import_linkedin_alerts(emails)`，准备级）：解析后写进暂存库，`site` 为 `linkedin`（和 JobSpy 的 LinkedIn 岗位一样：补全原文不读 LinkedIn，JD 状态算待补，补抓按公司去官方招聘系统找），`strategy` 和来源为 `linkedin_alert`，公司写进 `intent_agent_company`。暂存库已有同一链接（JobSpy 已经抓到）时不动，计为已有。写完立即同步进主库（同 `discovery_status` 的同步）。抓取正在运行时拒绝，等它结束再导入。`discovery.linkedin_alerts.enabled: false` 时拒绝。

不进定时任务：定时任务没有邮箱。

**返回**：`emails`、`jobs`（解析出的岗位数）、`without_title`、`ignored_links`、`new`（新进暂存库）、`already_staged`、`synced`（同步计数）。

**邮箱**：工具本身不连 Gmail。`/fetch-jobs` 在宿主有 Gmail 搜索、读邮件工具时（项目投递那边用的 Gmail MCP 的 `search_emails` / `read_email`，或宿主自带的 Gmail 工具），按 `get_discovery_setup()` 返回的 `linkedin_alerts.gmail_query`（默认 `from:jobalerts-noreply@linkedin.com newer_than:2d`）搜邮件、读正文，交给这个工具；没有就跳过并在汇报里说明。

## 3. 去重

- 暂存库按链接去重：同一链接只有一行，先到的留下。LinkedIn 提醒和 JobSpy 抓到的同一岗位链接相同，只存一份；JobSpy 后来读到原文时照常写进这一行（jd-fetch §1 第 5 条）。
- 主库里 Simplify 的岗位和招聘板抓到的同一岗位是两条记录，由 `duplicates.py` 在投递清单和每日推荐里按申请链接合并（公司和标题相同、`apply_key` 相同）。Simplify 岗位的 `application_url` 就是列表给的链接，`link_key` 认得 Greenhouse、Lever、Ashby、Workday 等系统的岗位编号，链接结尾的 `apply`、`application` 和追踪参数不影响。

## 4. JD 汇报

`jd_coverage` 把这两个来源分别计为 `simplify_newgrad` 和 `linkedin_alert`（不并进 JobSpy 的 `linkedin`），照常统计新岗位数和各 JD 状态；它们本来就不带 JD，不出警告。

## 5. 配置

`configs/default.yaml`：

- `discovery.simplify_newgrad`：`enabled`、`url`、`max_age_days`；
- `discovery.linkedin_alerts`：`enabled`、`gmail_query`。
