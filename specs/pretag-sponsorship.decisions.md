# 预打标签读签证与身份限制：决定记录

## 1（2026-12-17）：三类限制都只打 `sponsorship.no_sponsorship`

spec §3 的 sponsorship 维度内置 key 只有 `sponsors`、`no_sponsorship`；完整打标签的规则写的是 "no_sponsorship when it says no sponsorship or requires existing work authorization"。仅限公民、US person、安全许可都要求应聘者已有身份，按同一条规则就是 `no_sponsorship`。完整打标签实际也这样用：在一份真实打标签数据上，绝大多数不担保类岗位标的是 `no_sponsorship`，更细的 key 很少。

更细的 key（用户在自己词表里按身份细分的 key 及其别名）是用户自己的词表，公开代码不写死，预打标签也不新造 key（新 key 要经用户或授权协调者选择）。代价：意图只 exclude 更细的 key、不 exclude `no_sponsorship` 的用户，从这一规格得不到预筛；需要时另开切片，按词表别名决定是否同时打更细的 key。

## 2（2026-12-17）：要求美国安全许可算不担保

美国政府安全许可（Confidential、Secret、Top Secret、DOE Q/L）只发给美国公民（Executive Order 12968 §3.1(b)；非公民只有极少数 Limited Access Authorization，不经雇主申请），所以写成必须持有或必须能取得安全许可的岗位，F-1 / OPT 和需要担保的人都进不去，和"必须是美国公民"同类。

"ability to obtain a clearance" 只在写成必须（must / required / requires）时算：取得资格本身就要求公民身份，但没有必须字样的条目常常出现在 "nice to have" 段落下，单句看不出是要求还是加分项，按精度优先不读。Public Trust、背景调查不要求公民身份，不算；UK 等其他国家的安全许可规则不同，不算。

完整打标签在这类岗位上大多不打 sponsorship 标签（实测见决定 6），所以这一类和 Haiku 的一致率低；逐条复核时按本决定判断谁对。

## 3（2026-12-17）：只拒绝新 H-1B 也算不担保

"unable to sponsor new H-1B petitions"、"will consider H-1B transfers but not new visa sponsorship" 字面上就是不提供担保；需要担保的应聘者（含 F-1 / OPT 之后要转 H-1B 的）进不去。同一篇另有一句不带否定词的接受转签说法（"H-1B transfers welcomed"）时按 spec 第 3 节整篇不读，交给完整打标签。

## 4（2026-12-17）：精度优先，整句和整篇放弃

预筛不写库，但被放一边的岗位不进完整打标签，用户也看不到；读错一条就丢一个可能合适的岗位，读漏一条只多花一次完整打标签。所以：

- 句子带保留语气（may、preferred、some、most、except 等）整句不读，不尝试理解语气作用在哪个从句上。
- 正文任何一句说提供或接受担保，整篇不读，不判断哪一句适用本岗位。
- 只按句子读，不按段落标题（"Preferred Qualifications"）判断条目性质。

## 5（2026-12-17）：规则写在单独的规格文件里

同日另有三个会话并行改其他模块；`spec.md` 只在 §10 第 31 条后加一句指向本文件，由协调者合并时改，避免同一文件冲突。

## 6（2026-12-17）：真实数据复核，按精度保留三类

在一份真实打标签数据的只读副本上，把完整打标签的不担保类标签当参考复核过精度：拒绝担保、仅限公民或同等身份两类和参考几乎完全一致，不一致的条目逐句复核后都是参考漏标（明说不担保、只接受转签不办新的 H-1B（决定 3）、写明必须是公民或 US person）；必须有美国安全许可一类和参考一致率低，命中句复核都写成必须持有或必须能取得，是参考没把安全许可当成身份要求（决定 2）。所以三类都保留。

没找回的主要是三种：正文太短或没有正文；带保留语气的句子（"may not be able to … support future H-1B sponsorship"）；参考本身过宽（只写 "must be authorized to work in the US" 也被标成不担保）。复核中发现并改掉的误读：只针对远程岗位的说法、"most positions"、表单行 "Required: No"、"not guaranteed"、"employer-sponsored health insurance"，以及一类出口管制条款在后面一句留了取得授权的路（spec 2.5）。另抽一致的样本，读法都对。

没有正文的岗位预打标签读不到，这部分仍要靠完整打标签。
