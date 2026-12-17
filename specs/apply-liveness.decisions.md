# 开浏览器前先看岗位还在不在：决定记录

## 1（2026-12-17）：已下架记成现有的 `failed`/`expired`，不加新状态

投递 agent 报 `RESULT:EXPIRED` 时，清单状态是 `failed`、原因 `expired`，§9 把它算作允许的失败「岗位已下架」，`apply_fill.LABELS` 已有展示文字。开投前判下架的岗位结果和这完全一样，周统计、失败分类、重试流程都不用改。备注里写明是开投前检查判的，和 agent 判的区分得开。

## 2（2026-12-17）：看板岗位先现拉完整列表，快照只作后备

建议的顺序是先看快照（免费）。但快照存的是按 `boards.yaml` 的标题、国家过滤后留下的岗位（`BoardSpec.keeps`），岗位改了标题或地点、或者用户改了过滤条件，都会从下一次快照里消失，这时岗位其实还开着。现拉的列表不过滤、按稳定的岗位编号比较，没有这个问题；一个看板一次请求，一步里同一看板只拉一次。所以看板岗位先现拉，拉不到才退回快照；Avature 没有现成的整板接口，只用快照。

快照判下架还要求更早的快照里出现过这个岗位，从没进过快照的（快照功能上线前抓的）不算。

已知的漏洞：Ashby 列表不含设为不公开（`isListed: false`）但仍可通过链接投递的岗位。这和抓取、选岗已有的「不在列表就算关闭」（`Store.is_open`）一致，不单独处理。

## 3（2026-12-17）：Greenhouse、Lever 不按单个岗位请求接口

建议对 Greenhouse 按 `boards-api.greenhouse.io/v1/boards/{token}/jobs/{id}` 逐个请求。看板来的岗位只存了稳定编号，没有单独存外部编号，Greenhouse 的 `absolute_url` 还常是公司自己的域名，要从链接里猜编号。复用整板列表更准。其他来源指向 Greenhouse、Lever 的链接走通用页面检查：Greenhouse 下架岗位跳到 `?error=true`（2026-12-17 实测），Lever 下架岗位预期回 404（本次没有已下架的 Lever 样本，未实测）。

## 4（2026-12-17）：Workday 用页面自己调用的 cxs 接口，只认 404

Workday 岗位页是脚本渲染的，下架的岗位页面也回 200（2026-12-17 实测两条已下架岗位都是 200）。cxs 接口对开着的岗位回 200 和岗位 JSON，对不存在的路径回 404。部分已下架岗位回的是 403（`S22 permission denied`），开着的岗位也见过回 403 的，意义不明，按 `unknown`。

## 5（2026-12-17）：正文短语只看可见文字

2026-12-17 实测：一个还开着的 Dayforce 岗位页原始 HTML 里有「has expired」「no longer accepting」（脚本里的翻译表），Google 招聘页原始 HTML 里有「job not found」。去掉脚本和样式后再匹配短语。

## 6（2026-12-17）：不经过联网经历闸门

`network_experience.request` 在有闸门时会把成功的请求留成进行中，直到下一次请求或解析结束才收尾；同一站点上紧接着的投递 `guard.begin` 会看到进行中标记，把岗位判成 `network_paused`。检查是一次只读 GET，不记进闸门，直接用 httpx。代价是检查遇到的 429 不会让站点冷却。

## 7（2026-12-17）：LinkedIn、Indeed 不请求

按用户的要求（账号和风控风险），主机是 LinkedIn、Indeed 及其子域的链接不请求，只在 `application_url` 指向雇主网站时查雇主网站。没有 `application_url` 的 LinkedIn 岗位，这一检查判不了。

## 8（2026-12-17）：上线前的真实只读验证

在一份真实投递数据的副本上跑过只读检查（请求间隔 2 秒），对已下架和已投的岗位各抽一批。判下架的都逐条核实过确实已关（Greenhouse `?error=true`、页面 404、Workday 接口 404 后再用 Workday 搜索接口按需求编号确认）。判不了的主要是三种：没有雇主链接的 LinkedIn 岗位（决定 7）、相对地址的链接（SimplyHired `/out?...`、Talent.com `/redirect?...`）、Workday 回 403（决定 4）。所以召回的下界低，主要受 LinkedIn 岗位的占比影响。
