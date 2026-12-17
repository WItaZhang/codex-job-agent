# 公开 ATS 看板：SmartRecruiters、Workable 与登记表扫描

2026-12-17 协调者按用户要求提出。直接读公司 ATS 公开接口是转化最高的岗位入口，但看板只有用户手工配置的那些。本规格管两件事：岗位来源多支持两种公开 ATS（SmartRecruiters、Workable）；新增一个不花 token 的命令，扫一遍社区登记表里的看板，按「命中过滤词的美国岗位数」排出候选看板，供用户挑选后再手动加进 `boards.yaml`。

只产出候选文件，不改 `boards.yaml`，不改日常抓取的看板范围、意图、label。

## 1. 新增的两个看板类型

`boards.yaml` 的 `provider` 多了 `smartrecruiters`、`workable`，`board` 是看板标识（登记表里的 `board` 字段，也是招聘页网址里公司那一段），用法和 greenhouse / lever / ashby 相同，`title_include` 同样适用。规则沿用已有三种：只请求固定的 HTTPS 接口地址；看板标识由字母、数字、下划线、连字符和点组成，第一个字符是字母或数字（Ashby、Lever 有 `affinity.co` 这样带点的看板；这条对已有三种同样适用）；一个看板任何一次请求失败或返回的结构不对，整个看板算失败，不当成空板；岗位内容是不可信输入。

| 类型 | 列表接口 | 原文 |
|---|---|---|
| `smartrecruiters` | `https://api.smartrecruiters.com/v1/companies/<board>/postings`，每页 100 条按 `offset` 翻页，直到某页不满 100 条或读满 `totalFound` | 列表不带原文；日常抓取对过滤后的新岗位逐条读详情 `.../postings/<id>`，间隔 `discovery.smartrecruiters.request_delay_seconds`。单条详情失败只算这一条，下次抓取再读（和 Avature 相同） |
| `workable` | `https://apply.workable.com/api/v1/widget/accounts/<board>?details=true`，一次返回全部岗位 | 列表自带 |

字段：

- SmartRecruiters：标题取 `name`；链接是 `https://jobs.smartrecruiters.com/<board>/<id>`；地点取 `location.fullLocation`，没有时用城市、地区、国家拼；`attributes` 记 `country`（ISO 国家代码，大写）、`workplace_type`（`remote` / `hybrid` / `onsite`，两个标志都是布尔值时才记）、`department`、`function`、`employment_type`、`experience_level`、`published_at`。
- 两种类型和已有三种一样：`boards.yaml` 里写了非空 `company` 的看板，抓到的岗位带 `attributes.configured_company`，适用 spec.md 里对 Greenhouse、Lever、Ashby 显式公司名的同一条规则。
- Workable：同一个岗位在多个地点时接口会按地点拆成多条、`shortcode` 相同，这里合成一条，地点用 `; ` 连起来；标题取 `title`，链接取 `shortlink`（没有就取 `url`）；`attributes` 记 `country`（各地点的国家代码，`; ` 连接）、`department`、`employment_type`、`published_at`、`is_remote`。

## 2. 登记表扫描

命令：`intent-job-agent registry-scan --registry <目录>`，其余参数见 §2.4。

### 2.1 登记表

登记表是 career-ops 社区维护的看板名单（CC BY 4.0，署名见 `NOTICE.md`），目录结构 `<目录>/<ats>/*.ndjson`，每行一个 JSON 对象，用到的字段是 `ats`、`board`、`name`，以及可选的 `region`。路径由参数传入，代码里不写死。

- 只读 `greenhouse`、`ashby`、`lever`、`smartrecruiters`、`workable` 五个子目录；其他 ATS 的目录不读。
- `region` 不是 `us` 的 greenhouse / lever 看板跳过（本项目只请求这两家的美国接口地址），在报告里计数。
- 一行解析不了、缺字段，或 `board` 不是合法的看板标识，跳过并计数。同一类型下看板标识不区分大小写去重，保留先读到的那条。
- 已在跳过名单里的看板不扫：名单是 `discovery.registry_scan.skip_files` 列出的文件（位于数据目录下，格式同 `boards.yaml`，文件不存在就当作空），按 `provider` 和不区分大小写的 `board` 比较。

### 2.2 命中数

对每个看板用 §1 和已有的抓取函数读全部岗位（只读列表，不读 SmartRecruiters 详情），数「命中」的岗位：

1. 标题命中过滤词：和日常抓取的 `title_include` 规则相同（词首匹配，不区分大小写）。过滤词来自 `--title-include`；没给时取 `discovery.boards_file` 里所有看板 `title_include` 的并集；两处都没有就报错，不做不过滤的扫描。
2. 地点在美国或未知：岗位的 `attributes.country` 有国家代码时，看其中有没有 `US`；没有国家代码时，用打标签前的地点读取规则（`pretag`）读 `location`，再加上 Ashby 的 `secondary_locations`、Lever 的 `all_locations`：读出任何美国地点算命中；一个地点都读不出（空、`Remote`、只有城市名等）算未知，也算命中；只读出非美国地点不算。

每个看板记下岗位总数、命中数和前几条命中岗位的标题（条数 `discovery.registry_scan.samples`）。

### 2.3 礼貌和断点续跑

- 每两次请求之间至少等 `request_delay_seconds` 秒；一次运行最多发 `max_requests` 个请求，到了就停，剩下的留给下次。请求走本项目的网络记录（`network_experience`），被它暂停的站点这次跳过。
- 某个接口地址回 429，本次运行不再请求这个地址，没扫完的看板留给下次。
- 进度存在数据目录下的 `state_file`（sqlite）：每扫完一个看板立刻写入结果（成功或失败、时间、岗位数、命中数、样例标题、失败原因）。中途中断，已写入的看板不丢。
- 重复运行接着上次：成功的看板 `rescan_days` 天内不重扫，失败的看板 `error_retry_days` 天内不重试；`--retry-errors` 让失败的看板这次就重试。因请求上限、429 或网络暂停没扫完的看板不写结果，下次照常扫。
- 扫描顺序：五种类型轮流各取一个，同一类型内按登记表的文件名和行号，结果可复现。

### 2.4 参数

| 参数 | 含义 | 默认 |
|---|---|---|
| `--registry DIR` | 登记表目录（`.../employers/boards`） | 必填 |
| `--config` / `--workspace` | 本项目配置 | 同其他命令 |
| `--provider P` | 只扫这些类型，可重复 | 五种全扫 |
| `--title-include WORD` | 过滤词，可重复 | 见 §2.2 |
| `--max-requests N` | 本次最多请求数 | `discovery.registry_scan.max_requests` |
| `--limit-per-provider N` | 本次每种类型最多扫几个看板 | 不限 |
| `--retry-errors` | 失败的看板这次就重试 | 否 |
| `--output PATH` | 候选文件 | 数据目录下 `output_file` |

### 2.5 候选文件

每次运行结束（包括因上限提前结束）都根据进度库里所有成功、命中数大于 0、且当前不在跳过名单里的看板重写候选文件，按命中数从高到低排，同数时按类型和看板标识排。文件是 `boards.yaml` 的格式：每条有 `provider`、`board`、`company`（登记表的 `name`）、`title_include`（本次的过滤词，第一条用 YAML 锚点，后面引用），条目上方的注释写命中数、岗位总数和样例标题。样例标题和公司名是不可信的社区与岗位内容：去掉换行和控制字符、截断长度后才写进注释，公司名按 YAML 字符串转义。文件开头写登记表的出处和许可。

命令向标准输出打印一份 JSON 报告：本次扫了几个看板（成功、失败）、跳过的原因和数量、请求数、是否因上限或 429 提前结束、候选文件路径和候选条数。
