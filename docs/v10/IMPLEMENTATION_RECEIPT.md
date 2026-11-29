# V10 M1 Implementation Receipt

日期：2026-11-29。分支：`v10-minimal-mdt`。审查基准：`89bf0162b2c8dd39854edffe7636b72c4a8c49d5`（M0）；重建基线：`f1d54a03ed6dccfa29a3add768b2640eca3569a3`。

本回执与 M1 实现一同提交；该提交的完整 SHA 在交付消息中提供。运行元数据分别记录当时 HEAD 和全部 V10 运行源码、prompt、指南目录配置的 SHA-256 fingerprint，不能将未提交源码运行误称为已在最终 commit 上执行。

## A1–A4 减法式修正

- **事实可纠错**：`hydrate_draft(draft, patient_spans, evidence)` 校验全部原始 P ID；删除 `prepared_facts` 内容相等检查和 Prepare 使用过的 P 子集限制。Synthesize/Revise 可依原文增删改事实；Prepare 的 gaps 不再强制合入最终稿。没有事实版本管理或返源。
- **删除剂量正则**：删除 `CONCRETE_PARAMETER` 及自由文本参数扫描。保留参数的 E ID、执行条件和结构化引用检查；历史治疗与当前建议、数值正确性及正文/action 一致性由 reviewer 审阅。
- **受限报告固定化**：删除 `safe_for_restricted_text`。默认受限版仅原文镜像、固定提示、审阅状态及风险所指向的原文，不复制未审核 gaps/limitations/错误正文/修复指令，`actions=[]`、`decision_report_available=false`。危险提示使用原始 P 文本和固定人工评估提示，保留历史数值原文。完整准备、检索、草稿和审阅信息保存在本地内部 JSON。
- **删除修订目标比较**：删除 `material_targets_changed`、`_target_snapshot`；仅完全相同草稿 hash 被拒绝。所有有变化的候选交一次重审，输入包括上一版重大 findings；不得把 ID/措辞变化等同临床纠错。最多一次临床修订。

`pipeline.py` + `review.py` 从 M0 的 1,302 行降至 1,203 行；新增真实传输和检索 adapter 单独计入，不能把新旧总运行规模混为同一比较口径。

## M1 真实接口与边界

- 链路仍为普通 Python：`load → prepare → retrieve → synthesize → review → [revise + re-review once] → finalize`。没有 LangGraph、旧 Agent loop、Gate、仲裁、receipt hydration、Claim Lineage 或跨运行恢复。
- `boyue.py`：Boyue `/chat/completions` 的 function calling，Pydantic schema 校验。固定默认模型 `deepseek-v4.1-flash`、temperature 0、max output 16,000、单请求 150s、总 wall 600s、落盘预留 5s。API key 只取环境变量，不写配置/产物。
- `http.py`：直接 HTTPX，transport retries=0，不使用 SDK 自动重试；TLS 校验开启、禁止自动跳转、响应上限 8 MiB，异步 total deadline 覆盖整次请求。网络失败无隐式重发/模型降级。结构不合法最多一次显式重试，计入统一请求上限。
- `llm.py`：共享预算最多 8 模型请求、20 实际工具操作、250k 累计输入。保留 provider 真实 prompt/completion usage 和实际返回模型名。没有经过核实的该模型专用 tokenizer，因此请求前使用含 schema 的 UTF-8 保守上界预留，不再使用 `len(prompt)/4`；缺失 usage 单列 null，不伪记真实零。单次输入还受输入上界、配置上下文和输出预留约束，不截断患者原文。
- `retrieval.py` / `guidelines.json`：只读取已有本地指南数据，复用文本及其 pinned hash，不 import V9 runtime。每个 search 和每个原文 read 分别计数；定位为路径+行号+必要字符窗口，仅登记实际读取段落。先执行所有本地问题，再执行已计划的外部补证。
- 可选外部 adapter：PubMed esearch+efetch 摘要、openFDA 说明书选定段落、OncoKB mutation annotation。每个实际 HTTP 操作各计一次；查询/读取异常、无结果、未启用、隐私拒绝、时间边界与预算耗尽分开记录，不撤销已有证据。
- 外部查询只能来自 schema 枚举医学词条、药名、基因/变异/癌种；不发送自由文本 query、病历或身份字段。当前受控词表/变异范围有限，未支持者保留缺口，不能替换为别的患者特征。
- Prepare/Retrieve/Synthesize/Review/Revise 均接收 `clinical_as_of` 与 `knowledge_cutoff`，分别表示患者决策时点和允许检索的知识上限。检索截止明确时排除晚近或无法核实发表日期的来源；部分日期按区间末日保守处理。病例时点后的来源若可用，仍须明确历史适用性。
- CLI 默认真实 Boyue；只有显式 `--test-mode` 才创建 fake provider，编程接口也要求显式 fake 配置。实际接口错误不会回退到 fake。

## 工程验证

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q mdt_v10/tests

PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m mdt_v10.cli \
  -f mdt_v10/tests/fixtures/synthetic_case.txt --out /tmp/mdt-v10-runs --test-mode
```

- 56 项 synthetic/隔离 transport 检查通过；退出码 0，约 1.1s。覆盖事实补充纠错、自由文本历史剂量、有效结构化参数、受限版无数值危险指令泄漏、重审原 findings、时间变量传递、真实请求 envelope/usage、总超时、实际工具预算/部分成功保留和外部查询隐私。没有依靠增加模型审核轮数修复问题。
- 真实本地指南 smoke：`symptomatic brain metastases local therapy`，一次搜索+两次原文读取，登记两条 ASCO-SNO-ASTRO 指南段落；路径、物理行号、原文 SHA-256 均可定位，无检索失败。
- 一次独立上下文对抗式代码审计在 live 前执行，发现并逐条核实两项 P1：空审核对象默认空 findings，以及 provider 配置异常提前退出缺少终态。已分别改为 findings 必填、请求前配置校验且零请求生成原文受限版，并补针对性回归；非法 URL 解析异常也转存配置错误；这两项修复经同一独立审计者复核闭合。无新增审核轮次或 fallback 模型。

## 单例真实运行

仅一例本地授权病历，经移除直接身份字段后输入；不开展 M2 全病例评估。病历、内部草稿、报告及私有映射不提交 GitHub。

- 沙箱连接尝试：两个模型传输操作均 ConnectError，真实 usage 未获得；0 次工具，`partial / not_generated`，退出码 2，受限原文报告正常落盘。
- 首次实际联网运行：Boyue 确认两次 HTTP 200，实际返回模型均 `deepseek-v4.1-flash`；输入 6,603、输出 19,099 tokens，117.206s，0 次工具。Prepare 返回事实与检索计划为空；综合稿的 sections 引用了未返回的 actions，`unknown section action IDs`，`partial / not_generated`、退出码 2。没有以 HTTP 200 冒充完整报告。
- 一次统一接口修正：发送给模型的 schema 对所有结构字段要求显式返回（Python 运行层默认值保持）；保留 nullable，不做病例规则。输出上限统一从 12k 改为 16k，超长截断 finish reason 不接受为有效结果。原始 provider 响应仅存本地内部 JSON，便于复核接口失配，不进入医生报告。修正后仅复验同一输入一次，结果见下。

### 首轮单例复验（真实自动审阅，未放行）

- Run：`20261129T103004_a673a469f75c`，同一脱敏输入 SHA-256：`cbf26611836c4c19e82897e2d60e5390c6e75949790126e770ec0edad92757f4`。原始输入仅记录 hash 与私有映射，未提交。
- 实际返回模型均 `deepseek-v4.1-flash`，temperature 0，输出上限 16,000。4 次实际请求：Prepare 1、Synthesize 2（首次达到输出上限，按固定机制只重试一次）、Review 1。输入合计 **40,571**、输出合计 **49,866** tokens；wall time **298.8545s**；未触发临床修订。
- 7 次实际工具操作：本地指南搜索 1、原文读取 2 成功；PubMed 搜索 3、openFDA label 读取 1 在 HTTP 200 后因传输层重复解压失败。登记 2 段真实指南；OncoKB 未在该病例计划中调用，不能声称 live 验收通过。
- 正常产出内部 `draft.json` 和 `review.json`，以及默认受限 `report.json/md/html`。`execution_status=partial`、`review_status=unresolved_material_findings`、`decision_report_available=false`、`clinical_approval=false`；CLI 退出码 **2**。确定性 findings 0；真实 reviewer 发现 **2 major、2 minor**。重大问题为遗漏既有组织的检测执行路径，以及放疗建议所引段落缺乏语义支持；一项重大问题标记当前来源不足以修复，因此未启动一次临床修订。该判断是模型筛查结果，尚未经医生验证。
- 运行源 fingerprint：`f086fc3dde0ff4aa9cdee10c1bdf76e689d9daadb58846fe4e7876d8c9b80373`。该次报告使用的是后述传输修复之前源码；**没有将后续接口 smoke 冒充完整病例重跑**。

| 本地文件 | 文件字节 SHA-256 |
|---|---|
| report.json | `ff67273d680a3a37f1e24f5555aabb5dacd5f0fb1ec670e7389b418a8b5ba301` |
| report.md | `39fffc1a06c6d8c791bb5816fbd62999036e7227e8b1330f132b472aada143b7` |
| report.html | `b4b9913ea1209c71322deda8be5cfe0aea3b5fdb01606e156d91958433708c6f` |
| 内部 draft.json | `f3d2a57d01a4d640885c9abbf63f69cd54fa62dc73828b6e91a0cad3d3ad0a1f` |
| review.json | `7cc346fa0c39cb37b3fcd3d0a5a348a6c10f54799a7fb5bc29af5d4b0cf81f50` |

### 外部传输修复与独立 source smoke

定位 `http.py` 在 `aiter_bytes()` 已解压后保留 `Content-Encoding` 重建 Response，导致重复解压；修复为删除不再描述实际正文的编码/长度/传输头。增加 gzip transport 回归，独立审计复核，无病例专用逻辑。

修复后仅用公开医学词条运行独立外部 smoke：PubMed search、abstract read、openFDA label read **3 操作全部成功**，读取 2 篇摘要与 1 份说明书选定段落，失败 0、模型调用 0；没有读取病例或重跑病例。最终运行源码 fingerprint：`f6b7f4207a9bed8399e1cc6665fa1a81e6e975e8d0dca0e5fbc9aa71b4db50cd`。该 smoke 仅证明这两个外部服务适配器的实际搜索/读取，不证明患者建议正确。

**上述首轮运行未通过完整可用决策报告验收。** 当时主要限制是指南检索可能命中题录/截断段落、原始提取文本质量、以及模型实际支持与适用性错误。保留该次失败；用户随后明确授权继续改善指南读取和一次修订，再固定配置复验一例，结果另列如下。

## M1 后续：指南读取与一次修订复验

本轮基线为已推送提交 `435f1c3140db50eb79a4dbc57ee63651c3228e43`，仍为同一 M1 脱敏输入；不增加病例数、不开展 M2，不因病例结果反复调整重跑。

- Prepare 接收实际本地指南目录（独立计一次工具操作），通过 `corpus_ids` 选择来源。Python 仅执行显式来源限制，不按癌种关键词自动路由。
- 本地检索从固定行窗/前 6,000 字符截取改为原始 Markdown 段落、通用文本相关性排序和最多三段实际读取。跳过参考文献章节；标题/问句降权和推荐段落升权只影响检索排序，不判定临床支持或发布资格。
- 长段落分窗保留前后相邻句及精确字符偏移，并披露完整原段落范围和 `paragraph_coverage=partial`。Synthesizer/Reviewer 明确不能用未读取的限制条件作反向推断。
- 重大 reviewer finding 标记当前来源不足时，允许在原有唯一一次修订中撤回无依据主张，同时纠正有依据的错误；必须保留必要诊疗问题。确定性来源损坏、审核 ID/目标无效仍阻断自动修订。未解决重大问题仍输出受限版；修订和重审次数上限不变。
- Prompts 同步强调来源人群、历史材料可及性、证据正文支持、actions 与正文一致及保留临床分析深度。没有病例 ID、专用阈值、额外模型或外部检索循环。

工程验证：**63 项通过，1.44s，退出码 0**。独立上下文对抗式审计发现一项 P1：分窗可能遗漏紧邻的限制句；已核实并增加前后句上下文、覆盖标记与针对性回归。独立审计者复核原复现及跨行限定句复现，3 项针对性检查通过，限定复核无剩余 P0/P1。该代码审计不等于临床审阅。

冻结运行源码 fingerprint：`9504bb03cd65c31deaa0af1fc03d9941b74b08318cd4a476395e62bb972666f1`。同版本本地指南 smoke 为一次搜索、三次读取，4 次工具、0 模型、0 失败；读取 ASCO-SNO-ASTRO 推荐/限制及 EANO-ESMO 放疗原段落，全部来源与 hash 可定位。

### 原配置单例复跑：检索成功，结构生成截断

Run `20261129T124915_e161a48a1224`，同一输入 hash，运行源码为上述冻结 fingerprint。实际模型均为 `deepseek-v4.1-flash`，未显式传 `reasoning_effort`，temperature 0、输出 16,000、请求 150s、wall 600s。

- **3 次模型请求**：Prepare 成功；Synthesize 两次均 `finish_reason=length`。输入 **36,976**、输出 **38,213** tokens，wall **279.251s**。两次综合分别报告 16,000 推理/0 正文，以及 11,673 推理/4,326 正文 token；第二次工具参数仍未完整结束，未把截断 JSON 当有效稿。
- **19 次真实工具操作、0 失败**：目录 1、指南搜索 4、原文读取 12、PubMed 搜索 1、摘要读取 1。来源去重后为 10 条指南段落与 2 条摘要，共 12 条 E。没有调用药品标签或 OncoKB，不能将启用选项称为本例服务验收。
- `execution_status=partial`、`review_status=not_generated`、`decision_report_available=false`、退出码 **2**。正常落盘受限 `report.json/md/html`；没有有效 draft，未进入 Review/Revise。这次是模型输出额度导致的结构生成失败，不是临床审核否决。
- 文件字节 SHA-256：report.json `0c27ba342c65672ecf014685fd1ab88a44b6d76eb7df75973f9b1f63fb96de5a`；report.md `4b1a389657e6f13ca3770061ff36e4609a4cf439d245c20f33fa25626258103b`；report.html `a67b8959bea950b82e6c43ede177d10ff18dd5ab234c80b1b0ecd5ad352dcd8a`。

### 统一推理配置与可观测用量

根据实际截断响应增加可选 `reasoning_effort=low|high|max`，未指定时仍不发送该字段。CLI 显式开关和 `run.json` 保存请求配置；真实 usage 中的 reasoning/text tokens 与 `finish_reason` 同时记录，缺失为 null。保留 temperature、输出上限、请求/工具/时间预算、一次结构重试和最多一次临床修订；不解析截断结果，不自动切换模型或推理配置。

接口依据为 DeepSeek 官方 Create Chat Completion 的思考模式与 `reasoning_effort` 说明（2026-11-29 查阅）：`https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/`。实际网关能力另做无病例的真实合成探测：首次 ConnectError，usage 未取得，保留失败；第二次显式 low 成功返回 `synthetic-ok`，1 请求、344 输入、59 输出（17 reasoning、41 text）、2.346s。provider 各 token 子字段与总量的少量差异按原返回保留，不强行补算。探测只验证参数接受与结构接口，不证明临床质量或网关内部配置。

新增配置/用量变更经独立审计，未发现可核实 P0/P1；截断值即使可解析也仍拒绝，单请求预算仍阻止重试。全套工程检查 **66 项通过，1.39s，退出码 0**；独立审计选跑 4 项通过。最终运行源码 fingerprint：`2de78afa5b4d09cef0539195598af2ddfd29f922dc00d5b347d21d3fbb85eea4`。

### 显式 low：五阶段真实链路完成，重审仍有重大问题

Run `20261129T131455_7c1750defa0e`，同一脱敏输入 SHA-256 `cbf26611836c4c19e82897e2d60e5390c6e75949790126e770ec0edad92757f4`；源码 fingerprint 为 `2de78afa5b4d09cef0539195598af2ddfd29f922dc00d5b347d21d3fbb85eea4`。除显式 `reasoning_effort=low` 外，模型、temperature、16k 输出、150s 请求、600s wall、8 请求/20 工具/250k 输入上限均相同，未在运行中调整。

| 阶段 | 实际请求 | 输入 tokens | 输出 tokens | reasoning tokens | text tokens |
|---|---:|---:|---:|---:|---:|
| Prepare | 1 | 5,301 | 5,141 | 2,493 | 2,647 |
| Synthesize | 1 | 17,322 | 15,303 | 9,576 | 5,726 |
| Review | 1 | 19,296 | 7,148 | 6,123 | 1,024 |
| Revise | 1 | 24,038 | 9,089 | 2,108 | 6,980 |
| Re-review | 1 | 21,285 | 8,159 | 7,457 | 701 |
| 合计 | **5** | **87,242** | **44,840** | **27,757** | **17,078** |

- wall **303.427s**；五次模型名均为 `deepseek-v4.1-flash`，结束原因均为 `tool_calls`；无结构重试，无额外审核轮次。
- **20 次实际工具操作**：目录 1、搜索 5、原文读取 14，实际执行失败 0，去重后 **13 条指南证据**。本地读取耗尽共享预算，另一次本地读取及计划中的 PubMed 搜索在执行前被阻止，分别记录 `budget_exhausted`；没有发生第 21 次操作。PubMed、label、OncoKB 均未在本次发出实际请求。不能把前次 PubMed 成功或独立 label smoke 合并成该次病例已取到这些来源。
- 内部初稿为 **11 facts / 8 actions / 10 sections**，修订稿为 **12 facts / 8 actions / 10 sections**。事实可补充，原文与证据未改变。修订保留了局部、系统、支持和随访讨论，没有靠删除必要领域得到空稿。参数证据不足时未虚构具体剂量；这不代表可执行参数能力已经验收。
- 初审为 0 确定性 findings、2 major/1 minor 模型 findings。修订补充了影像比较间隔的局限，并改写了放疗条款和系统治疗证据线次；重审仍有 **1 major/1 minor 模型 finding**，以及 **2 major 确定性引用绑定 finding**。后两项分别涉及限制说明正文与该节 E ID 列表未同步、顶层限制文本中的未绑定 E ID。模型的重大问题是放疗条款适用条件仍被简化；这是自动审核意见，尚无医生独立确认。
- 本例初审 major 均标记当前来源可修复，因此真实链路证明了“一次修订+一次重审”，但 mixed true/false finding 下撤回主张的路径目前仅有 synthetic 回归，不冒称已由本例验证。
- 终态 **`partial / unresolved_material_findings`**，`decision_report_available=false`、`clinical_approval=false`、CLI 退出码 **2**。默认 `report.json/md/html` 为原文与固定提示的受限版，**actions=0**。完整 `draft.initial.json`、`draft.revision.json`、`review.initial.json`、`review.revision.json` 及原始接口响应仅保留内部复核。

| 本地文件 | 文件字节 SHA-256 |
|---|---|
| report.json | `bd1776489b08e5e9b1be0c2179bed18e09e349fbb7cf844e0d7225e853d5d79b` |
| report.md | `82ea66a5513f954f70bdb6a6519be7a1dc21974a72ac21c54da8bfc8918232e4` |
| report.html | `3ee19aaac9931ce65c1b9cba6f889694b457d72a0b564c98b5d24fac37f4f83c` |
| 内部 draft.json | `a05686d7e78594e39d3b54674feea3895a51736194d3fcf74eb9909d96be5b4a` |
| review.json | `eda42e1c93723dcfbf0122eeac4d96f009b9d881cf96425a3ef6ef395c31bf45` |
| run.json | `f30080d0d6cddb86789f787c49f94bbee5e21cd5e5993adf61ff75ce914893c9` |

本轮两个配置的病例运行及合成探测失败均保留。**M1 的真实接口和完整五阶段执行已验证，完整可用决策报告仍未验收通过。** 本轮到此冻结实现和运行记录，不连续为该病例追加补丁、加审核或扩大预算。下一步应在统一方案中解决检索计划的预算分配、证据适用条件和输出引用契约；先核对真实报告价值，再决定 M2。病例与报告继续只保存在本地授权环境。

## 未验收范围

M2 代表病例/重复运行和 M3 医生独立盲审尚未开展。LLM reviewer 为自动筛查，永远不产生 clinical approval。PubMed 当前只读取摘要，不能替代关键剂量的适当原文；说明书只登记选定实际读取段落。受控外部词表、缺失发表日期、本地指南选择/文本质量及本地读取耗尽预算会限制证据覆盖。单一指南内部也可能命中其他分子背景段落，来源选择不等于患者适用性，须结合真实运行逐项汇报；不得用“适配器已存在”冒充服务 live 成功或医学正确。
