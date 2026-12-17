# 预打标签：从正文读签证与身份限制

2026-12-17 协调者提出（总决定编号合并时分配）：完整打标签（Haiku 子 agent）之前，`pretag.py` 只从结构化字段和职称读地点、工作方式、雇佣类型、级别，不读正文里的签证与身份限制。当日已打标签的 16782 条里有 1473 条（9%）最后被标成 `sponsorship.no_sponsorship` 或 `sponsorship.no_f1_opt`；意图把这类标签设成 exclude 时，这些岗位每条都先花一次完整打标签才被排除。本规格让预打标签从正文读出明确的拒绝担保、仅限公民或同等身份、必须有美国安全许可三类限制，标成 `sponsorship.no_sponsorship` 并算有把握，交给 spec §10 第 32 条的硬约束预筛。

本规格是 spec §10 第 31 条的补充，只加 sponsorship 这一个维度的读法；地点、工作方式、雇佣类型、级别的读法不变，不新增维度，不改完整打标签的规则。

## 1. 读出的标签

正文命中下面任何一类，且没有第 3 节的矛盾说法时，预标签加 `sponsorship.no_sponsorship`，sponsorship 维度算有把握。否则不打 sponsorship 标签，该维度没把握，交给完整打标签。

| 类别 | 意思 | 例子 |
|---|---|---|
| 拒绝担保 | 雇主说不提供、不能提供签证担保，或要求不需要担保就能工作 | "will not sponsor"、"unable to sponsor"、"not able to provide visa sponsorship"、"is not eligible for visa sponsorship"、"no immigration or work visa sponsorship"、"visa sponsorship is not available"、"must be authorized to work in the US without the need for current or future sponsorship"、"legal authorization to work in the US indefinitely is required"、"candidates requiring sponsorship will not be considered" |
| 仅限公民或同等身份 | 必须是美国公民、美国人（US person：公民、永久居民、难民、庇护）或绿卡持有人 | "must be a U.S. citizen"、"U.S. citizenship is required"、"this role requires U.S. citizenship"、"must be a U.S. person"、"applicant must be a (i) U.S. citizen or national, (ii) …"、"only U.S. persons … are eligible"、"restricted to U.S. citizens or lawful permanent residents"、"green card holders only" |
| 必须有美国安全许可 | 必须持有或能取得美国政府安全许可（Secret、Top Secret、TS/SCI、DOE Q/L，或写明 US/DoD/DOE/federal/national 的 security clearance） | "secret clearance is required"、"requires an active TS/SCI with polygraph"、"must possess an active Secret clearance"、"must be able to obtain and maintain a DoD Secret clearance"、"Clearance: TS/SCI" |

只读拒绝担保也打 `no_sponsorship`（完整打标签规则："no sponsorship or requires existing work authorization"）。后两类同样打 `no_sponsorship`：公民、US person、安全许可都要求应聘者已有身份，等于不担保。比 `no_sponsorship` 更细的 key（如用户词表里的 `no_f1_opt`）不由预打标签读出。

## 2. 句子级的读法

1. **先规整**：大小写不计，弯引号当直引号，"U.S."、"U.S.A."、"u. s." 当 "us"，"i.e."、"e.g." 去掉点，"U.S. Citizenship and Immigration Services" 当一个机构名（不算公民要求），去掉 Markdown 记号。按换行、句末标点（`.`、`!`、`?`、`;`）和项目符号分句，每句单独判断。
2. **问句不算**：以 `?` 结尾的句子（申请表问题 "Will you now or in the future require sponsorship?"）不读。
3. **保留语气不算**：句中出现下面任何一种说法，整句不读：may、might、could、preferred / prefer / preference、plus、nice to have、desired、desirable、beneficial、ideally、bonus、advantage、optional、not necessary、not required、some、certain、most、many、every、except、unless、exception、priority、guarantee(d)、if required / if needed / if applicable、where required / where applicable、as needed、remote roles / remote positions / remote jobs，以及句末的 "as required"、句末以冒号结尾或冒号后是 No / N/A / None 的表单行（"US Citizenship Required for this position: No"）。仅限公民和安全许可两类句中出现 "if" 也不读。
4. **"sponsor" 的其他意思不算**：拒绝担保一类里，句中出现 clearance、export、license、benefit、401k、insurance、health、retirement、event、tuition 而没有 visa、immigration、H-1B、work authorization、work permit、green card、non-immigrant 时不读（"does not sponsor new security clearances"、"without sponsorship for an export license"、"we do not offer employer-sponsored health insurance"）。
5. **公民句的放宽说法**：仅限公民一类里，句中同时允许其他工作身份（authorized to work、eligible to work、work/employment authorization、visa、EAD、H-1B、OPT、TN），或公民要求只是安全许可、出口许可证的条件（"Q-level clearance requires U.S. citizenship"、"you must be a U.S. citizen to be considered for a security clearance"、"… without an export license"）时不读。正文任何地方写了可以取得出口授权或许可证（"or be eligible to obtain the required authorizations from the U.S. Department of State"、"the company's ability to obtain any required export control license"）时，整篇不读仅限公民一类：这类出口管制条款给其他人留了路，而且常被换行拆到别的句子里。
6. **安全许可的取得能力**：写成必须（must / required / requires）的 "ability to obtain"、"be able to obtain"、"eligible to obtain" 算第三类；只列出 "Ability to obtain a Secret clearance" 而没有必须字样的条目不读。UK 等其他国家的安全许可、Public Trust、背景调查不算。

## 3. 矛盾说法

正文任何一句（不含否定词、不提 clearance）说提供或接受签证担保时，整篇不打 sponsorship 标签：例如 "we sponsor visas"、"we do sponsor visas!"、"we provide H1B visa sponsorship"、"visa sponsorship is available"、"sponsorship provided"、"H-1B transfers welcomed"、"open to visa transfers"、"sponsorship: yes"、"we may offer immigration sponsorship"。这样 "we do sponsor visas! however, we aren't able to sponsor visas for every role" 这类说法交给完整打标签。

## 4. 范围

- 只读 `job.description`；没有正文（空 JD）时不打 sponsorship 标签。
- 预筛照 spec §10 第 32 条：有把握的 sponsorship 标签命中 exclude，或意图里 sponsorship 有 require 而读出的标签不满足时，岗位先放一边；预筛不写库，意图改了岗位会回来。
- 被放一边的岗位不进完整打标签，所以不会有 Haiku 的 sponsorship 标签；已经打过标签的岗位不受影响。
- 完整打标签的 sponsorship 规则（`DIMENSION_TAG_RULES`）不在本规格里改。
