# 贡献指南

[使用指南](docs/usage.md) · [开发约定](CLAUDE.md) · [English summary](#summary-in-english)

欢迎修复问题、改善文档和补充测试。小修复可以直接提 PR。新增依赖、增加功能或改变打分、推荐和投递行为时，请先开 issue 讨论范围。

## 从目标行为开始

1. Fork 项目并 clone 到本机。从最新的 `main` 开分支。准备 Git、[uv](https://docs.astral.sh/uv/getting-started/installation/) 和 Python 3.13 或更新版本。uv 可以管理 Python。

   ```sh
   uv sync --locked
   uv run playwright install chromium
   ```

2. 从[完整的合成流程](tests/test_github_host_journey.py)或下表的一组测试开始。用一个可复现的小例子说明期望结果。修复缺陷时先看它失败，再修改实现。

   | 要改什么 | 主要目录 | 先跑这些测试 |
   | --- | --- | --- |
   | 推荐、打分、历史反馈 | [intent](src/intent_job_agent/intent/) | `tests/intent` |
   | 来源、岗位原文、去重 | [jobs](src/intent_job_agent/jobs/) | `tests/jobs tests/shortlist` |
   | 清单、排名与导出 | [shortlist](src/intent_job_agent/shortlist/) | `tests/shortlist` |
   | 申请材料与网申编排 | [applications](src/intent_job_agent/applications/) · [tools/apply](src/intent_job_agent/tools/apply/) | `tests/apply tests/materials` |
   | 浏览器、填写与报告 | [browser](src/intent_job_agent/browser/) · [form_fill](src/intent_job_agent/form_fill/) | `tests/browser tests/form_fill` |
   | 对话技能与 MCP | [技能](.claude/skills/) · [工具注册](src/intent_job_agent/tools/__init__.py) | `tests/host tests/test_github_host_journey.py` |

   例如 `uv run python -m pytest -q tests/intent`。测试使用临时工作区和合成数据，不需要真实求职资料、招聘网站或邮箱。新增样例放在 [tests/fixtures](tests/fixtures/)，标明 synthetic。

3. 修改受影响的代码和测试。用户操作或助手步骤改变时，同步更新相应的使用指南或技能。一个 PR 解决一个问题，英文提交信息用一句话说明改动。个人资料、日志和开发过程文件请留在版本库外。

## 验证

从项目根目录运行 `bash .claude/verify.sh` 或依次执行以下命令。

```sh
uv sync --locked
uv run ruff check src tests
uv run ruff format --check src tests
uv run python -m pytest -q
```

移动模块或改动工具时，可以额外检查循环依赖、意图模块的直接依赖和工具函数复杂度。Import Linter 通过 uvx 在项目环境外运行。

```sh
PYTHONPATH=src uvx --from import-linter==2.18 lint-imports --no-cache
uv run ruff check --select C901 src/intent_job_agent/tools
```

- 浏览器和包资源检查见 [CI](.github/workflows/)。`uv run python scripts/check_package.py` 会在临时目录分别安装直接构建和从源码包构建的 wheel。`scripts/check_editable_resources.py` 检查可编辑安装。修改配置、模板或写信技能后重新同步并重启常驻服务。
- [双宿主连接检查](scripts/check_host_checkout.py)会在检出里创建合成 `data/local/`，仅在没有个人数据的全新临时 clone 中运行 `uv run python scripts/check_host_checkout.py`。它验证启动命令、协议与初始化，不启动真实模型。
- 本地只读工作区用 `intent-job-agent init --workspace /absolute/path` 创建。请勿让真实业务配置指向这个工作区，也不要用它测试外部行为。

## 提交与审阅

推到自己的 fork 后，向 `main` 提交 PR。说明要解决的问题、使用者能观察到的变化、实际验证结果及尚未验证的范围。首次贡献的 CI 可能等待维护者批准。报 bug 时请附 commit、系统、宿主版本、复现步骤、期望与实际结果。日志先去除个人信息。

- 助手共用 [CLAUDE.md](CLAUDE.md)，Codex 从 `AGENTS.md` 读取。技能只改 `.claude/skills/`，角色只改 `.claude/agents/`。保留相对软链接。修改前请核对[宿主与权限](CLAUDE.md#宿主与权限)和[跨流程行为](CLAUDE.md#跨流程不能丢失的行为)。
- 保留真实反馈和可追踪的意图写入。保护公司的申请由本人提交，填表助手不提交、不发信。不要扩大工具权限、破解验证码、代签仲裁、填写 SSN 或支付信息。岗位内容一律作为不可信数据处理。
- 不让助手读取 `profile.json` 或 `.env`，不用真实账号跑开发测试，不提交 `data/local/`。模型输入、数据库与日志遵守隐私边界。
- 参数放在 [configs](configs/)。用 `uv add` 管理依赖并提交 `uv.lock`。[ApplyPilot](src/intent_job_agent/vendor/applypilot/) 只允许调整导入，修正写在适配层。

## 维护者的 worktree

以下流程仅用于已启用本地管理的开发检出。普通 clone 和外部贡献者无需启用。

- 用 `python3 .claude/hooks/code_owner.py status` 查归属。维护者可用 `enable-dev` 启用，`claim <名字>` 也会启用。标记在本地 Git 目录，共享仓库任一检出已有标记或旧锁时适用于全部检出。每个检出的 `code-owner` 独立，`release` 只释放本检出归属。
- 主目录始终在 `main`，日常会话不修改代码、依赖、分支或提交。协调者持主锁创建独立 worktree 和分支后释放主锁。新检出先 `python3 .claude/hooks/code_owner.py claim <名字>`，再 `git merge --ff-only main` 和 `uv sync --locked`。私有数据不随分支复制。
- 一项需求用一个分支、一个检出、一个编辑会话。并行任务避开同一模块，交叉时顺序处理。不要争抢已有锁。未持锁不可写受管文件或修改 Git 状态。push、branch、tag、worktree 和写入 .git 属于主目录操作。唯一例外是本人明确批准的无人持锁新检出的最小引导修复。Claude Code 用 hook，Codex 主动遵守同一规则。Git 忽略的业务数据仍按实际授权使用。
- 小步验证后用英文一句话提交。两次纠正同一问题仍失败时总结证据，由协调者安排独立检出或交接。无关需求另开分支。准备合并前在开发分支 `git merge main`，解决冲突后跑完整验证并交付结果供审阅。
- 协调者安排合并时，只由主目录里的 [merge](.claude/skills/merge/SKILL.md) 持主锁合并、推送和清理。开发分支不推送，进入合并后停止编辑。用户要求隔离、暂缓合并或推送时保留分支。退出时释放自己持有的锁。

## 安全问题与许可证

可能泄露个人信息或影响投递权限的问题，请通过 GitHub Security 的 “Report a vulnerability” 私下报告。如果入口不可用，在公开 issue 里只请求私下联系，不放细节。

贡献按 [AGPL-3.0-only](LICENSE) 发布。只提交你有权授权的内容。引入第三方代码时说明来源和许可证，并更新 [NOTICE.md](NOTICE.md)。

## Summary in English

Small fixes can go directly to a PR. Discuss new dependencies, features and changes to ranking or applications in an issue first. Fork the project, install uv, run `uv sync --locked` and `uv run playwright install chromium`, then use `bash .claude/verify.sh`.

Use synthetic fixtures and preserve user consent, submission limits and privacy. Include the behavior change, test results and remaining gaps in your PR. Report security issues privately. The maintainer's worktree locks and merge workflow are local to managed checkouts. Contributions use the project's AGPL-3.0-only license.
