# Codex Job Agent

在 **Codex** 或 **Claude Code** 里找工作。每天看一小组岗位，用真实反馈调整推荐，把合适的机会放进投递清单，再让助手选简历、填网申。

[快速开始](#快速开始) · [使用与配置](docs/usage.md) · [填表与提交](docs/usage.md#投递) · [开发指南](CONTRIBUTING.md)

![用合成数据生成的本地岗位总榜，今日新岗位排在前面，可以按申请状态查看](docs/assets/ranking.png)

## 每天怎么用

| 你想做什么 | Codex | Claude Code | 可以接着说 |
| --- | --- | --- | --- |
| 抓岗位，去重并更新总榜 | `$fetch-jobs` | `/fetch-jobs` | “今天有哪些新岗位？把榜单给我。” |
| 看推荐，调整长期偏好 | `$today` | `/today` | “以后优先考虑做搜索和推荐的岗位。” |
| 查看或更新待投清单 | `$apply-list` | `/apply-list` | “清单里第 1、2 个已投，第 4 个跳过。” |
| 选简历，填写申请 | `$apply` | `/apply` | “只填刚才清单的第 3 个，停在提交前，我来检查。” |

**推荐怎么变准？** 每天最多 7 个推荐、3 个探索，都遵守硬性条件。你可以只回一行。

```text
1+  2-需要坐班  3?地点读错了
```

第 1 个想投，第 2 个因坐班不想投，第 3 个只更正岗位信息。其余岗位不算反馈。助手会用历史判断检验偏好修改，列出影响，等你选择或按你的明确委托处理。你也可以选“这次不改”。

**清单跟推荐有什么区别？** 清单会查整个岗位库，合并同一职位的多个来源。跳过某个岗位、临时只看某一类岗位，都不会改变长期偏好。上图的网页勾选只保存在当前浏览器。要让助手记住状态，请用对话清单编号或岗位链接告诉它。[清单与榜单](docs/usage.md#清单与榜单)

## 快速开始

准备好 Git、[uv](https://docs.astral.sh/uv/getting-started/installation/) 和一个可用的宿主。uv 可以安装项目需要的 Python 3.13 或更新版本。

```sh
git clone https://github.com/WItaZhang/codex-job-agent.git
cd codex-job-agent
uv sync --locked
uv run playwright install chromium
```

在 Codex 打开项目，或在仓库根目录运行 `codex` 或 `claude`。审阅项目配置并连接 `intent-agent`，把下面的括号换成你的要求。

> 先检查工具连接。我想找［岗位方向］，地点是［国家或城市］，希望［远程、混合或现场］。请整理我的偏好和搜索设置，缺信息就问我。核对后再初始化，先不联网抓取，不投递。

准备好后，授权助手访问你选的来源，运行 `$today` 或 `/today`。也可以[先用合成岗位试一遍](docs/usage.md#用示例岗位试用)。已经在用这个项目的人请看[升级步骤](docs/usage.md#升级)。

## 填网申前

- [申请资料](docs/usage.md#投递)单独配置。前台用 Codex 时，填表后端仍需要 **Claude Code CLI、Chrome 和 Node.js**。默认只选简历，可选的求职信栏留空。
- 可以说“只填不交”。自动提交需要你明确授权具体范围。保护名单里的公司和无法确认公司的岗位，始终停在提交前，由你本人检查并提交。遇到验证码、仲裁、SSN 或支付要求会停下。[处理待办](docs/usage.md#恢复或报告被拒绝时)
- 个人文件和历史默认保存在 Git 忽略的 `data/local/`。完成任务所需的信息会交给相应模型和目标网站。请勿把密钥或私人档案贴到对话里。[数据与费用](docs/usage.md#数据去向下载与费用)

[岗位来源](docs/usage.md#岗位从哪里来) · [定制简历](docs/usage.md#按-jd-定制简历可选) · [指定材料](docs/usage.md#指定材料与开放题) · [联网记录与恢复](docs/network-experience.md) · [支持范围](docs/usage.md#支持与验证范围)

---

Python · SQLite · MCP　|　[共享技能](.claude/skills/) · [源码](src/intent_job_agent/) · [端到端样例](tests/test_github_host_journey.py) · [贡献指南](CONTRIBUTING.md)

采用 [AGPL-3.0-only](LICENSE)。岗位发现和投递复用了 [ApplyPilot](https://github.com/Pickle-Pixel/ApplyPilot)，详见[来源与致谢](NOTICE.md)。
