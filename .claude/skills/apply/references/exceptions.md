# 网申中的例外处理

沿用 [apply](../SKILL.md) 的原清单、材料版本和授权。发现停止指令时立即 `stop_applying()`，不等排查结束。以下情况都不能扩大权限或换工具绕过。

## 中断与恢复

**原页已处理。** 有本人消息或页面证据表明实际门槛已解除时，按原 `job_ids` 调 `prepare_resume(job_ids)`。先查是否已经提交，确认可接续后用返回的准确编号和摘要 `resume_applying(job_ids, summary)`。`problems` 未解决就保留该岗位，不关其他页面。原本只填或现在受保护的仍只填。找不到原页、浏览器身份变化或地址重复时不得接管同地址页。仅代码确认主动关闭的页面可按原范围重开。

**本人现在有空。** 用 `prepare_resume(live=true)` 准备整份待办，也可传 `job_ids` 或按 `gates` 选择 `captcha`、`login_issue`、`sso_required`、`email_verification`。展示摘要后 `resume_applying(job_ids, summary, live=true)`。一次只等一个岗位，每 20–30 秒 `apply_status()`。出现 `needs_you` 立即报告序号、公司、网站、`todo` 及剩余时间。

只按本人实际回复调用 `gate_reply(answer, job_id=job_id, user_report=user_report)`。好了用 `done`，暂时跳过用 `skip`，不再处理用 `decline`，本人已交用 `submitted`。后两项必须有明确原话，审计只记无隐私的消息定位。不得代答或代过验证码。用户叫停立即结束等待并保留岗位。默认等 10 分钟，超时由工具关页并退回清单，同一岗位第三次仍未解决按工具结果计失败。逐个报告结果，不主动放弃。

**从头重试。** 先查明原因，只有明确未提交、未被挂起、确有重试依据且在授权内的岗位，才能 `mark_applications(job_ids, status="pending", actor="delegated_coordinator")`，再用 `prepare_apply_batch(only=job_ids, stop_before_submit=true)`。指定清单加原 `selection_id`。`only` 本身不保证只填，允许提交时仍须独立判断授权。`maybe_submitted`、`interrupted` 和 `held` 不用此路径强行重置。

**独立填表。** 先用 `form_fill_status()` 看每项 `status` 和 `agent_result`。运行 `done` 只表示结束，`incomplete`、`gate`、`stuck` 以及读回字段数量都不能证明已填好。`blocked` 用来源 `run_id` 与 `source_job_id` 查 `get_form_fill_gate(run_id, job_id)`。遵守[原页接续、验证码和重开规则](../../../../docs/form-fill-resume.md)。只用原清单与原页 `resume_form_fill(list_path, run_id, job_id)`，已有接续回执就沿用。只有用户要求从头重做时才按最新来源写 `revisit`、`restart_from`、`restart_reason`。独立流程永不提交、发信或更新批次待办。

## 材料例外

**必须交信。** 若 `cover_letter_required`，停下该岗并告知本人。用户要求写信或明确仍要申请该岗时，按 [cover-letter](../../cover-letter/SKILL.md) 每 5 个岗位交给一个 [cover-letter-writer](../../../agents/cover-letter-writer.md)，最多同时 4 批且受宿主槽位限制。每岗只派一次。无法按角色名派生时将完整角色定义交给独立子 Agent，权限不变。保存并通过校验后，按前述条件重试。

**指定材料的开放题。** [指定材料与开放题](../../../../docs/usage.md#指定材料与开放题)使用配置 `open_answers.neon`。先检查 `skydive.neon.connected`，未接通就报 `neon.problems`。禁止 AI 作答的题目始终交本人。已知原题或 `open_question_pending` 的 `OPEN_QUESTION:` 逐题调用 `ask_open_question(selection_id, handoff)`。提供原岗位 `job_id`、实际 `resume_id`、`question`、`kind`、`max_chars` 与 `ai_allowed`。未给长度时按题型设合理上限。

每题单独运行。只有 `verified` 的答案才可在原岗重跑时原文粘贴。`reply_checked` 只代表本地格式通过。若 `needs_owner`，原样展示答案和待确认内容，仅在本人实际回复后再次调用，传 `user_report` 和适用的 `user_text` 原话。未回复不用此答案。核验失败说明原因，不改写、不转用其他模型或答案库、不自行发送。全部核实后按前述条件带原编号重试。

**草稿与定稿。** `apply_status()` 或 `form_fill_status()` 有 `open_answers` 时用 `open_answer_pairs()`，告诉用户会只读观察填好的标签页以读取本人定稿。改完尚未交时用 `open_answer_pairs(read_now=true)`。每次按 `questions` 原样问一两题，选项在前、本人自由填写在后、0 跳过。只转达实际回答 `open_answer_choice(question_id, option, user_report)`，本人文字原样放入 `text`，修改入库题型再给 `question_type`。本人中文需译成英文入库时给 2–3 个忠实译法作为 `renderings`，让本人在新问题中选择。不要代选原因或决定是否入库。

## 公司保护

`careful_companies` 只有本人明确要求才能增删。名单缺失、空或未知公司不能自动提交，不能为了推进而清空保护。保护同时覆盖网页和邮件。

删除配置不会取消已记录的保护。仅在本人明确要求解除时，按真实请求从 `applicant.yaml` 删除对应条目，再调用 `release_careful_companies(companies, user_report, actor="user")`，附真实请求和定位。收到 `decision_id` 后准备新批次。旧批次仍只填，再加入名单会恢复保护。审计参数不能证明身份。
