# 使用与配置指南

[项目首页](../README.md) · [首次设置](#首次设置) · [找岗位](#岗位从哪里来) · [维护清单](#清单与榜单) · [填网申](#投递) · [恢复](#恢复或报告被拒绝时) · [升级](#升级)

## 首次设置

先按[快速开始](../README.md#快速开始)安装依赖。只看推荐和清单时，准备好下面两份配置就能开始。需要填写申请时再准备个人资料。

### 连接项目工具

| 宿主 | 在仓库根目录操作 | 技能示例 |
| --- | --- | --- |
| Codex | 打开仓库，审阅 [项目配置](../.codex/config.toml) 及工具权限，按宿主提示信任项目。技能列表没刷新时重启宿主。 | `$today` |
| Claude Code | 运行 `claude`，审阅 [项目设置](../.claude/settings.json) 和 [MCP 服务](../.mcp.json)。若 `claude mcp get intent-agent` 仍显示待批准，在交互界面完成连接。 | `/today` |

让助手调用 `get_discovery_setup()` 并返回检查结果。新环境报告缺配置也能说明服务已经连通。每位用户在自己的会话里决定助手能访问哪些来源、账号和岗位。项目工具许可不会替你做出业务授权。

### 配置与初始化

| 写入位置 | 管什么 | 什么时候改 |
| --- | --- | --- |
| [`data/local/intent.yaml`](examples/intent.example.yaml) | 岗位方向、地点、工作方式、硬性条件和可选薪资下限 | 首次初始化。之后在对话中改数据库里的偏好。 |
| [`data/local/searches.yaml`](examples/searches.example.yaml) | 关键词、地区、来源与搜索过滤条件 | 想扩大或缩小抓取范围时。 |

链接指向示例。可以自己复制，也可以口述要求让助手准备。先核对城市、职级和排除条件，再让助手调用 `initialize_intent("data/local/intent.yaml")`，用 `get_intent()` 复查。修改初始 YAML 不会更新已保存的意图。如果新增了城市或岗位方向，同时检查搜索设置能否抓到这类岗位。

普通使用走项目自带的 `--config configs/default.yaml`。开发用的 `init --workspace` 只能读取本地状态，禁用联网、浏览器、邮件、投递和业务写入。

### 用示例岗位试用

在单独的测试检出里完成初始化，再把下列要求发给助手。

> 把 docs/examples/jobs.example.json 的合成岗位复制到 data/local/jobs.json。只导入这份文件，给岗位打标签，展示推荐和清单。不要联网抓岗位、读邮件或发起申请。

这会写入当前检出的数据库。示例可能不匹配你的硬条件，推荐数量会少于十条。宿主理解和打标签仍消耗模型额度。

### 启动故障

- 找不到 `uv` 时，检查启动宿主的终端能否执行 `uv --version`，再重启宿主。
- Python 版本不合适时，从项目根目录运行 `uv sync --locked`，让 uv 准备 Python 3.13 或更新版本。
- 看到 `not a git repository` 时，检查是否在 clone 的目录里。ZIP 解压版只能从包含 `pyproject.toml` 的项目根目录启动。用前面的只读调用确认连接。
- 需要网页补全文本时先运行 `uv run playwright install chromium`。Linux 可能还需要[浏览器系统依赖](https://playwright.dev/python/docs/browsers)。

## 调整推荐

下文用 Codex 的 `$` 写法。Claude Code 把 `$` 换成 `/` 即可。

| 你说的话 | 助手怎样处理 |
| --- | --- |
| “今天有什么？” | `$today` 优先沿用当天已选的编号。还没抓过且有授权时先抓。默认最多 7 个推荐和 3 个标明的探索位。 |
| “1+ 2-需要坐班” | 记录 1 想投、2 不想投和原因。真实反馈与现有偏好冲突时，再讨论怎么改。 |
| “3?地点读错了” | 查岗位原文，核对同岗其他来源，纠正标签。保留长期偏好。 |
| “以后尽量避开坐班” | 提出长期偏好修改，展示历史影响后由你选择，或按明确委托处理。 |
| “这批只看远程” | 生成独立清单，下一次普通清单仍用原偏好。 |
| “清单第 2 个跳过” | 只更新申请状态。再次想投可以改回待投。 |

未回复的岗位不会变成负反馈。偏好按六档表达，从排除到必须满足。硬条件约束推荐和探索，可定期复查被排除的岗位。薪资只设软下限。经历与背景资料不参与偏好打分，日常反馈也不会改写个人事实。

当需要校准时，先确认原因，再比较改法。每个候选方案都会用有效历史反馈重新打分。你可以选编号、提意见或选“这次不改”。已被新选择取代的判断保留记录，退出后续回放。

## 岗位从哪里来

`$fetch-jobs` 处理新岗位和当天未打完标签的队列，再刷新清单。再次运行会接着处理已有进度。每个来源独立报错，某个来源失败时仍可以处理其他来源和库里的岗位。

| 来源 | 如何启用 |
| --- | --- |
| JobSpy | [搜索设置](examples/searches.example.yaml)里配置关键词与地区。支持 Indeed、LinkedIn、Glassdoor、ZipRecruiter、Google Jobs 等。 |
| Workday、网页提取 | [`employers.yaml`](examples/employers.example.yaml) 和 `sites.yaml`。缺文件时用 ApplyPilot 自带列表，偏加拿大。写 `employers: {}` 和 `sites: []` 可关闭。 |
| 公司招聘板 | [`boards.yaml`](examples/boards.example.yaml) 支持 Greenhouse、Lever、Ashby、SmartRecruiters、Workable 和 Avature。可请助手检查指定公司看板，选中后再加入。 |
| 应届岗位 | 默认包含 SimplifyJobs 的 New-Grad 列表。开关和发布时间范围见[配置](../configs/default.yaml)。 |
| LinkedIn 职位提醒 | 启用 `linkedin_alerts` 且你授权当前宿主搜索、读取 Gmail 时，按配置查询并导入，最多读取 20 封。 |
| 已收集的岗位 | 将[岗位 JSON](examples/jobs.example.json)放在数据目录里，告诉助手“导入 data/local/jobs.json”。 |

### 补全正文和打标签

岗位显示“JD 待补”时，系统会尝试从官方来源补齐正文。页面内容较少时可能用无窗口 Chromium 重读。`discovery.show_browser_window` 控制是否显示窗口。

- 可选模型只用于网页提取和补全文本等增强步骤。需要时由你自己在 `data/local/.env` 配置 `GEMINI_API_KEY`、`OPENAI_API_KEY` 或 `LLM_URL`。缺少配置会跳过相应步骤，仍可尝试确定性提取。不要把密钥贴在对话里。
- 地点、工作方式、职级等先由代码粗筛。明确违反硬条件的岗位暂缓处理，意图变化后重新判断。完整标签由宿主的岗位标注助手生成，默认每天上限 2,000 个。没打完的留在队列。
- 来源受许可、地区、限流和页面变化影响。按你获准使用的网络环境设置 `INTENT_AGENT_PROXY`。人工暂停只能在取得相应处理证据后解除。在线助手会在抓取和投递后整理[脱敏记录](network-experience.md)，未完成的复盘可以下次接续。

### 扩展来源

已有 [career-ops](https://github.com/career-ops-hq/career-ops) 检出时，可扫描其看板登记表。把路径改成本机的实际目录。它会访问招聘板，按标题和地点统计候选，支持中断后接续。

```sh
uv run intent-job-agent registry-scan --config configs/default.yaml --registry /path/to/career-ops/employers/boards
```

结果在 `data/local/boards.candidates.registry.yaml`。选好后再更新 `boards.yaml`。独立的大公司榜单使用 `big_companies.yaml` 和独立数据库，入口为 `uv run intent-job-agent big-companies --config configs/default.yaml`。加 `--no-judge` 可跳过模型精排。

## 清单与榜单

`$apply-list` 从整个岗位库合并同岗来源和城市。明确想投的岗位优先，其余按匹配度排序。标过不想投的岗位、已关闭岗位和已处理的申请会被排除。因地点拒绝时可以只排除对应城市。

普通清单默认展示前 20 条，包含理由和其他来源链接。顶部的一致率对照最近 7 个有反馈的标注日，反映当前偏好与这些判断的吻合程度。

| 去哪里看 | 顺序和状态 |
| --- | --- |
| 对话清单、`data/local/apply/<日期>.json` 和 `.csv` | 文件含全部待投岗位。按上一次对话清单说“1–5 已投，7 跳过”，助手会同步同一岗位的其他来源并刷新清单。 |
| `data/local/apply/ranking.html` | 今天首次抓取的岗位排在前面，各组按分数排序。浏览器会立即保存本页勾选，刷新后归类。勾选不会写回数据库。 |
| 一次性清单 | 例如“这次只看机器学习工程，最多 8 个”。生成单独的 JSON、CSV 和 `selection_id`，保留原清单，不纳入后来新增的岗位。 |

**网页排名和对话编号可能不同。** 从网页更新状态时，请提供链接，或能唯一确定岗位的公司、职位和地点。临时清单看不到结果时先核对筛选条件。将临时清单交给填表功能还需要[指定材料](#指定材料与开放题)，默认只填。

## 投递

`$apply` 使用本机的 **Claude Code 命令行、Chrome 和 Node.js（含 npx）**，前台用 Codex 也需要这些程序。可以先说“检查申请材料和本地程序，不连邮箱，不开始填表”。检查通过只能说明资料和程序就绪，登录状态需要另行确认。

### 准备资料

所有路径默认相对于 `data/local/applicant/`。先看合成示例，按本人情况填写。

| 文件 | 需要准备什么 |
| --- | --- |
| [`applicant.yaml`](examples/applicant/applicant.example.yaml) | 简历的 PDF、正文、适用方向，以及必须提供的 `careful_companies` 名单。可选自定义选简历规则、写信技能和只读材料目录。 |
| [`profile.json`](examples/applicant/profile.example.json) | 由你本人在本地填入联系方式、工作许可、薪资、EEO 和必要的招聘网站登录资料。不要写 SSN 或银行卡信息。 |
| [`answers.yaml`](examples/applicant/answers.example.yaml) 与 [`checklist.yaml`](examples/applicant/checklist.example.yaml) | 标准答案与填表要求。工作许可、薪资、EEO 和申请资料冲突时先核实。 |
| [`open_answers.yaml`](examples/applicant/open_answers.example.yaml) | 可选。本人认可的长回答和写作习惯。 |

- 用 `onsite_ok` 指定可以接受现场或混合办公的地点，`relocation` 写搬家题的英文回答。未配置时沿用个人档案中的城市，搬家按不能搬处理。更改推荐偏好不会替你改这些事实。
- `apply_agent_read` 只列愿意交给投递助手的资料目录。不能是根目录、用户主目录或包含 `data/local/` 的目录。使用自定义求职信技能时，也请核对其所需文件。
- [后端 Gmail](gmail-setup.md) 可选，需要本人单独授权。没有它仍可在网页填表，邮箱验证交给你，暂停邮件投递。填表助手只可搜索和读取邮件，不能发信。

### 决定做到哪一步

| 指令 | 结果 |
| --- | --- |
| “先帮我看这批能不能投” | 检查清单、简历和缺项。只看清单不会启动网页。 |
| “给这三个岗位填表，我自己交” | 逐岗匹配简历、填写、读回核对，给出报告和待办，在提交前停下。 |
| “授权自动投递刚才确认的这些岗位” | 在授权范围内，普通岗位可直接提交。保护公司和公司未知的岗位仍由本人检查并亲手提交。发邮件还需要相应授权。 |

只说 `$apply` 且没有明确授权记录时，助手先整理材料和范围。普通批次默认最多 30 个，`review_first=0`。明确授权自动投递后不会先抽查前五份。要求只填时，助手应在每一批和重试中传 `stop_before_submit=true`。

默认选简历，留空可选求职信。必填时会报告 `cover_letter_required`，你可以再决定要不要写。执行业务时可能勾选必填的条款、隐私和信息属实确认。请事先核对申请资料。**自动提交可能无法撤回。** 即便要求只填，自动化浏览器也无法对未知网站提供绝对的防误提交保证。

### 全权委托与保护公司

授权只覆盖本人说明的范围。助手可从本次对话或宿主保留的明确指令沿用授权，直到你更改或撤销。跨会话能否继续取决于可核对的历史。助手不能代你创造个人事实、岗位反馈或确认记录。

- `careful_companies` 会核对同一岗位的其他来源和常见公司后缀。缺名单先停，空公司或未知公司只填。受保护的邮件申请也不能代发。
- 只有本人明确要求才增删名单。删除时要按原请求更新配置，并由助手用 `release_careful_companies` 记录解除。只删配置不会取消已经记录的保护。旧批次保留原限制，需要重新准备。
- 遇到仲裁协议、SSN、支付或明确禁止 AI 回答的筛选题时停下。验证码和真人验证由本人处理。禁止猜测个人事实或绕过网站限制。

### 恢复或报告被拒绝时

| 当前情况 | 可以怎么说 |
| --- | --- |
| 需要登录、单点登录或验证码 | “我已经在原标签页处理好了，继续刚才的岗位。” 助手先核对原页、公司保护和是否已有回执。 |
| 你暂时不在 | “我不在，按刚才授权的范围继续。” 助手尝试只关掉该岗位自己的门槛页，将它留下待办，再处理下一项。 |
| 你回来了 | “逐个处理等我的验证码。” 在场时默认每次最多等 10 分钟。可回复“好了”“跳过”“不处理了”“已投”。跳过保留待办，不处理了才放弃。 |
| 想停下 | “停下。” 尚未开始的不会启动。只填工作会中止，进行中的自动提交会先收尾，避免结果不明。 |
| 工具重启、可能已提交或状态更新被拒绝 | “先查当前申请状态和回执，不要重投。” 结果不明时先核实，不能直接改回待投。 |
| 报告缺截图 | “先读回结果和未保存原因。” 工具无法确认联系方式遮挡时会省略截图。不要因此重新申请。 |

运行时请暂时不要操作投递 Chrome。默认单岗超过 5 分钟无输出会被判为卡住。登录等门槛会保存在待办里，同一岗位第三次仍受阻时按工具结果记录。结束后查看逐岗报告、打开过的网站和邮件检查单。可以问“这周提交了多少，哪些还要我处理？”统计按尝试记录计算。

已有原页时，助手只恢复身份核验通过的那一页。只有程序确认自己关闭过的门槛页，才可按原范围重开。独立填表使用不同的回执，详见[原页接续与验证码交接](form-fill-resume.md)。

### 开放题答案库（可选）

1. 在 `applicant.yaml` 中写 `open_answers: open_answers.yaml`。按[示例](examples/applicant/open_answers.example.yaml)填入题型、原题、定稿和来源。只有 `status: accepted` 供后续作答参考。
2. 不要放邮箱、电话、地址、所在城市或个人链接。超过 `open_answers.max_chars`、重复编号或格式错误会在检查时报告，先更正再填表。
3. 只填流程在本地保存脱敏的草稿和定稿。运行结束后，工具默认每 5 秒只读观察仍待检查的页面，不点击或提交。说“改完了”可以马上读一次。可设置 `open_answers.watch.timeout_seconds` 限时，默认不限时。
4. 遇到回执、关页或离开该站时停止观察。错过了定稿就标记未读到。重写超过一半时会询问原因。是否收进答案库、用哪段文字，由你本人选择，也可跳过。

草稿和定稿保存在 `data/local/open-answers/pairs/`，不会交给岗位标注和偏好分析模型。自动提交的岗位不走这套人工改稿流程。

### 指定材料与开放题

普通清单默认用本地申请资料。一次性筛选的 `selection_id` 只对应原来选中的岗位。进入申请前，助手通过 `get_apply_setup(materials_only=true, selection_id=...)` 检查指定材料、未核实事实和开放题通道。阻塞时先处理缺项，不打开申请页面或连接邮箱。

指定材料模式使用 Neon 对每道开放题单独生成并核验答案。连接状态看 `skydive.neon.connected`。只使用对应岗位和简历已经核验过的答案。题目禁止 AI 作答、需要本人确认或核验失败时交给你处理。筛选条件、材料设置和回答核验都不会额外授权提交。

#### Qianqian mode（可选）

适用于有相同结构的本地简历项目。按[示例](examples/applicant/materials.example.yaml)准备 `data/local/applicant/materials.yaml`。写本地根目录、准确分支名、方向和允许用作素材的面试笔记。切换不会覆盖原 `applicant.yaml`。在仓库根目录执行以下命令，可用 `--config` 指定配置。

| 目的 | 命令 |
| --- | --- |
| 查看模式和来源状态 | `.venv/bin/python -m intent_job_agent.materials status` |
| 检查新来源和 PDF 文本提取，保持开关不变 | `.venv/bin/python -m intent_job_agent.materials check` |
| 核验后开启 | `.venv/bin/python -m intent_job_agent.materials on` |
| 恢复原材料配置，来源离线时也可用 | `.venv/bin/python -m intent_job_agent.materials off` |

- Git 和 Poppler 的 `pdftotext` 核对 `final/` 下的 PDF 与 TeX。两份文件最近一次变更要属于同一发布提交，工作区内容要与提交一致。检查失败时停下，不会自动换来源。
- 方向、角色、写法与数字清单取自 `.claude/resume-eval/`。源项目的 `rec_algorithm` 在这里对应 `recommendation_algorithm`，通用机器学习用 `general_mle`。未发布的数字不能作为增加数字的依据。
- `interview/` 中只使用明确列出的笔记。两种模式的信件分别保存。简历升级后重新选择，按需要重新准备求职信。
- `pending_facts` 只列待核实的字段组。签证担保、到岗时间和住址等信息要本人核实。未核实会阻止投递和填表，关闭模式也不会解除。更正资料后按本人明确指令更新相应标记。

### 按 JD 定制简历（可选）

用 `$resume-tailor <岗位编号>`，或贴岗位原文和英文短名。给对应简历配置 `tex`，再让 `applicant.yaml` 的 `resume_tailor` 指向[定制配置](examples/applicant/resume_tailor.example.yaml)。

本机需要 Tectonic、Poppler。macOS 可用 `brew install tectonic poppler`。生成配套求职信 PDF 还需要 Chrome 或 Chromium。完整定制使用独立的 Claude Code 评价进程，启动前检查上下文隔离。Claude 注入的账号邮箱是已知例外。`host: auto` 使用 Claude，评价消耗额度，用量记录在 `data/local/resume-tailor/`。

### 投递和日常浏览共用一个 Chrome（可选）

默认使用本工作区专属的空 Chrome 资料目录。第一次要重新登录，后续复用。你也可以指定自己独立的求职浏览器。这个实例的所有标签页可能对投递助手可见，标题和地址也可能进入记录。只开求职相关页面，留意本机调试端口的访问风险。

1. 在 `applicant.yaml` 设置 `chrome_user_data_dir`，如 `~/Library/Application Support/Google/Chrome-Jobs`。选新目录重新登录。路径不能是 Chrome 默认资料目录或其子目录，不能在 `data/local/browser/` 下，也不能含软链接。
2. 运行 `uv run intent-job-agent chrome --config configs/default.yaml` 打开。之后投递会复用这个实例。用其他方式打开的实例需要显式登记。
3. 若只允许连接已有实例，同时设 `chrome_attach_only: true`。用实际浏览器进程 PID 和完整的调试 WebSocket 地址登记。先让旧任务收尾，下面的值仅为示例。

```sh
uv run intent-job-agent chrome --config configs/default.yaml \
  --adopt-existing ws://127.0.0.1:9334/devtools/browser/INSTANCE-ID --pid BROWSER-PID
```

登记只核验实例，不开始投递。可通过 `apply.browser_executable` 指定真实 Chrome 二进制文件。只连接模式下，实例退出或重启后要重新登记，原待办不会自动迁移。要改回专属浏览器，一起移除 `chrome_user_data_dir` 和 `chrome_attach_only`。

## 数据去向、下载与费用

个人配置、简历、岗位与历史默认存放在 Git 忽略的 `data/local/`。不要把密钥或私人档案贴进对话或提交到仓库。

| 环节 | 哪些信息会离开本机 |
| --- | --- |
| 搜索与标注 | 招聘来源收到搜索请求。宿主模型接收岗位内容、偏好和相应反馈。可选模型服务可能收到提取页面的上下文。 |
| 材料与投递 | 写作助手接收获准使用的材料。投递用的 Claude Code 和招聘网站按任务收到申请资料与联系方式。启用 Gmail 后会使用相应邮箱能力。 |
| 安装和运行 | uv 和 Playwright 下载依赖及浏览器。投递时 npx 可能下载[锁定版本的浏览器和邮箱工具](../configs/default.yaml)。 |

宿主、投递后端、简历评价和可选模型使用各自的订阅或 API 额度。启用前请核对本地配置与服务计划。

## 升级

1. 停止抓取和投递，退出项目 MCP，备份整个 `data/local/` 和自定义配置。备份含私人资料，请自己妥善保管。
2. 更新源码，运行 `uv sync --locked`。若 Playwright 版本变化，重新运行 `uv run playwright install chromium`。
3. 重启宿主和 MCP，先检查已有偏好、清单和待办。不要让两个版本同时使用同一数据库。升级可能迁移数据，旧版本未必能读取新库。

## 支持与验证范围

主要开发环境为 macOS arm64。Linux CI 覆盖合成流程、浏览器和打包检查。Linux 桌面投递未全面验证，Windows 尚未验证，部分脚本依赖 POSIX。

[离线流程测试](../tests/test_github_host_journey.py)覆盖抓取、校准、清单和填表交接。合成数据能验证这些操作之间的关系，无法预测真实网站的成功率。贡献和本地验证见[开发指南](../CONTRIBUTING.md)。
