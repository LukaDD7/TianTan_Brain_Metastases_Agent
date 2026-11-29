# V10 M1 收敛、M2 初步验证与M3准备实施回执

更新：2026-11-30（Asia/Shanghai）。本轮审查基准：`4cb1c5c357c1e1bbc24d67e9a99e9b1e4108ef2f`；当前完整结果见本文末尾连续实施章节及 `PILOT_EVALUATION.md`。

本轮已完成11次授权实验：M2为7/8完整科研稿、4/8默认完整报告；全11为9份完整科研稿。82项工程测试通过。Pro对照超时，无内容强弱结论；M3只准备材料，未开展医生盲评或临床验收。所有临床批准false，病历/报告/trace仅本地。运行冻结提交与最后小修分开记录，不把未live验证补丁冒称已跑过。

以下保留M0/M1历史阶段回执，阶段限制与测试数量按当时记录理解；本轮连续授权覆盖旧“不开展M2”限制。

历史日期：2026-11-29。分支：`v10-minimal-mdt`。审查基准：`89bf0162b2c8dd39854edffe7636b72c4a8c49d5`（M0）；重建基线：`f1d54a03ed6dccfa29a3add768b2640eca3569a3`。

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

## M1 收敛实施：A–D（基准 29f4722）

本轮审查基准为 `29f47226d522df0f8e92124136cf97604919c2e1`。目标是合理使用既有工具预算、简化引用表示并提供真实完整稿供独立科研评价；不以自动审核零 findings 作为完成标准，不开展 M2。本轮 A–C 完成后仅允许一次相同输入、固定 `deepseek-v4.1-flash`/`reasoning_effort=low` 的病例复验；不加请求/工具预算、修订轮数或模型。

### A：基础证据、专项和补读

- 实际检索顺序为各指南问题的一次搜索与一次原文读取 → 已计划的专项 → 余量轮流补读。最多五个指南问题、目录一次，基础最多 11 操作，为专项留下最多 9 操作；没有外部计划或专项未启用/缺少凭据时不消耗实际操作，余量返还补读。不强制调用任何来源。
- 搜索最多三条候选的排序不变，基础只读首条。相同源文件 hash/字符窗口在读取前复用；外部同一请求和不同 PubMed 问题命中的同一摘要集合复用本 run 已成功响应，不再次读取，也不把已有证据误记为空。失败请求不会隐式重试。
- `retrieval.json.plan` 保存每题 source_type、baseline/external/supplement、计划操作数、实际工具索引（零起算）、登记 E ID、完成/复用/跳过状态与原因。补读预算不足明确记 skipped，不撤销已成功的基础来源；需要的基础/专项失败仍进入 gaps。`run.json` 继续统计每次实际操作，20 次上限不变。

### B：结构字段是引用唯一权威

- `evidence_ids`、患者事实与行动关联由模型按语义填写；HTML/Markdown 根据结构字段展示章节、行动及参数来源，无须正文重复 ID。
- 审核前只移除已在相应结构字段绑定、且独立成组的重复引用标记，例如 `[E0001]`；不增补结构关联，不删除包含实质说明的文本，不清除未知 ID。每次处理的阶段、目标、字段与 ID 保存到 `run.json.citation_normalizations`。选定草稿、审核 hash 与科研稿 hash 绑定同一规范化对象。
- 正文提及真实 ID 但未作同字段结构关联，只产生 `representation/minor`；渲染标注未关联，不自动补挂。不存在的 ID 明确报错并在科研视图标为“无效引用”，不显示为有效来源。结构化未知来源仍在 hydration 被拒绝；来源 hash、参数来源/条件、患者事实及时间检查保留。真实证据的语义支持和患者适用性继续由 reviewer 审阅，重大医学 finding 不被表示修正规则掩盖。

### C：本地授权科研评价稿

- 有结构有效的选定 `draft.json` 时额外输出 `draft_review.html`，确定性渲染该稿全部十章、行动、原始 P 与当次 E 原文，不调用模型。来源使用本 run Registry，不能把无效/损坏来源显示为有效引用。
- 显著标记 AI 研究草稿、自动审核状态、未获临床批准、不可直接执行；`clinical_approval=false`。`run.json` 分别记录 `draft_evaluable`、`draft_review_available`、`selected_draft_sha256`、科研 HTML 字节 hash、默认 `decision_report_available`。findings 单独保存在匹配草稿的 `review.json`，不内嵌到临床内容中，供后续科研盲评流程使用。
- 默认报告继续 fail-closed；有未解决 major/critical 或审核不可用时依然输出受限版且 actions 为空，exit code 含义不变。没有有效完整草稿则不生成科研评价稿；写盘失败不会留下可冒充成功的默认产物或科研稿。

### 针对性验证与配置冻结

- 现有 V10 套件及 A–C 针对性回归 **74 项通过，1.60s，退出码 0**。五题指南+专项的 synthetic 检查实际分配为目录 1、基础 10、专项 4、灵活补读 5，共 20；另验未启用专项返还预算、读取前去重、不同 PubMed 问题复用摘要、规范化先于审核、结构化引用独立展示、未知 ID 不隐去、语义重大问题继续受限、科研稿与选定修订 hash 匹配和科研写盘失败状态。
- 按用户范围仅进行一次 A–C 独立上下文有限复核，未发现可核实 P0/P1；独立选跑 convergence/pipeline/adversarial 三组 **42 项通过**。复核者未联网、未读取病例或私人报告；不扩大为新一轮无边界审计。这是代码检查，不是医生评价。
- 本地真实指南读取 smoke：目录 1、搜索 1、基础读取 1、余量读取 2，共 **5 次工具、3 条 E、0 失败**；未调用模型或外部服务。
- 冻结运行源码 SHA-256：`847a11ed22f476a058a50e185054a2ae8a7b82f6fd9875d78cdb7f054df0e398`。同一输入 hash 仍为 `cbf26611836c4c19e82897e2d60e5390c6e75949790126e770ec0edad92757f4`；deepseek-v4.1-flash、reasoning_effort=low、temperature 0、16k 输出、150s 单请求、600s wall、最多8请求/20工具/250k输入不变。源码运行时 HEAD 仍为审查基准，最终提交通过相同生产源码 fingerprint 绑定，不能误称提交后另跑了一次。

### D：唯一一次固定配置真实复验（事实关联未通过）

Run `20261129T142632_61b284becb30`，输入、运行源码与冻结配置完全匹配。运行结束后未修改生产源码、prompt 或配置，**未再调用模型重跑病例**。

| 项目 | 实际结果 |
|---|---|
| 基础结构与完整稿 | 第二次综合返回可解析的 ReportDraft：10 facts、8 actions、10 sections；但两条 action 引用本稿 facts 不存在的 `F0011`，hydration 拒绝，未成为结构/来源关联有效的 ClinicalDraft |
| 默认报告 | `report.json/md/html` 正常生成受限原文版，actions=0 |
| 本次科研评价稿 | 无有效选定 ClinicalDraft，`draft_evaluable=false`、`draft_review_available=false`，没有伪造 `draft_review.html` |
| 自动审核 | `not_generated`；没有执行 Review、Revise 或 Re-review，也无 `review.json`。不能把未评估说成零医学 findings |
| 执行/默认可用性 | `partial`、`decision_report_available=false`、`clinical_approval=false`，CLI 退出码 **2** |
| 实际工具 | **20 次**：目录 1、基础搜索 4+读取 4、PubMed 搜索 4+摘要读取 4、灵活原文补读 3；所有实际操作成功，无基础/专项失败 |
| 来源 | **14 条去重 E**：7 条指南、7 条 PubMed 摘要。label、OncoKB 未在实际模型计划中请求，没有强制凑服务调用 |
| 未执行项 | 5 个可选补读因剩余预算不足记 skipped；另一个补读复用已有 E，不发新操作。基础问题和计划中的 PubMed 全部已取得来源 |
| 模型/时间 | deepseek-v4.1-flash/low，**3 次请求**，**245.618s**；没有新增审核、模型或工具预算 |

| 阶段 | 输入 tokens | 输出 tokens | reasoning tokens | text tokens | 结果 |
|---|---:|---:|---:|---:|---|
| Prepare | 5,301 | 4,736 | 2,110 | 2,625 | tool_calls，成功 |
| Synthesize 1 | 15,127 | 16,000 | 13,311 | 2,688 | length，按已有机制只重试一次 |
| Synthesize 2 | 15,204 | 11,528 | 2,816 | 8,711 | tool_calls，基础 schema 可解析；后续患者事实关联拒绝 |
| 合计 | **35,632** | **32,264** | **18,237** | **14,024** | provider 原始 usage 保留 |

各临床检索问题的原文与用途保存在本地 preparation/retrieval 文件，GitHub 仅发布去除病例内容的来源类型与映射：

| 问题序号 | 基础指南 | PubMed 摘要 | 补充/复用指南 |
|---|---|---|---|
| 1 | E0001 | E0005、E0006 | E0012 |
| 2 | E0002 | E0007、E0005 | E0013 |
| 3 | E0003 | E0008、E0009 | E0014 |
| 4 | E0004 | E0010、E0011 | E0012（读取前复用） |

这次失败属于 **患者事实 ID 关联完整性**：action A0001/A0008 使用 F0011，而实际本稿只返回 F0001–F0010。没有将它按词面重新绑定到其他事实，未绕过用户要求保留的患者事实关联检查。表示层重复引用未形成 major 阻断；但本次在 normalization/临床审核之前失败，因此 B 的真实规范化与新稿 C 的完整生成没有在这次 live 中走到。患者事实的医学正确性、证据语义支持、适用性、临床安全与分析深度均 **未由本轮自动 reviewer 评估**；不能从这次关联失败推定模型医学能力或报告临床质量。

| 本次落盘文件 | 文件字节 SHA-256 |
|---|---|
| report.json | `08b78dee88eea15473ac36ddc3ebfb3cf71d11e263d6c8033e5080bcef3cc73d` |
| report.md | `184a484e8032648e2c41d7edadbd738c9ef4c237a2b8684abc1f1c292c55f8f7` |
| report.html | `57d8229ed20f034cf4680cad286583767eefe0aa53cc2118efa8f9f2d229b55f` |
| run.json | `abe3801598f8013a421b3ab49b4d8bd6c5a567f4d65a264f66fcbaa46425b2bf` |

### 已有完整稿的本地科研评价产物（历史来源，非本次生成）

为让已有完整内容可供外部审查者在授权环境独立评价，使用本轮确定性 Renderer 对历史运行 `20261129T131455_7c1750defa0e` 的实际选定 `draft.json` 生成 `workspace/traces/v10_m1_convergence/retrospective_20261129T131455/draft_review.html`。**0 次模型、0 次检索**。未改动历史原稿、默认报告、审核或 run.json；配套复制完全一致的原 `review.json` 并保存本地来源 manifest。

- 历史选定稿为 12 facts、8 actions、10 sections；原自动审核状态仍是 `unresolved_material_findings`，默认决策报告不可用，`clinical_approval=false`。原有适用性与表示问题保留，不以新的 Renderer 视图冒称重新通过审核或临床批准。
- 页面顶部明确写出历史 run 与本次失败 run 的区别；全部原始 P/E 文本使用历史同一输入和 Registry。已验证 10 个章节、全部 P/E 原文、选定稿/审核 hash、显著禁止直接执行提示；findings 独立存放，科研评价稿未内嵌审核描述。
- 选定草稿 canonical SHA-256 `0ba34e73da96fae888f7361668c4e6606473ebbf8b5c5d8da89f95a0aa51958e`；原 draft 文件 SHA-256 `a05686d7e78594e39d3b54674feea3895a51736194d3fcf74eb9909d96be5b4a`；原 review 文件 SHA-256 `eda42e1c93723dcfbf0122eeac4d96f009b9d881cf96425a3ef6ef395c31bf45`；科研 HTML SHA-256 `330516c7c77734032f63bf4ec97cc3f5194fb131e5617d83447f133a059bafea`。

**本轮 A–C 已实现并有针对性工程验证；D 只执行一次，未取得新生成的关联有效完整稿。** 预算分配在真实检索中成立，历史完整稿已经能供本地科研评价；完整新稿与临床可用性仍未验收。未进行病例定制补丁或连续重跑、未加审核轮数/预算、未实现模型路由或多模型机制、未开展 M2。后续临床比较与模型能力诊断应使用固定原始输入/Registry 和独立评价；本次不据未执行的临床审核作能力结论。病例、科研稿和私有 trace 均不提交 GitHub。

## 旧M1阶段未验收范围（历史）

以下为连续实施前的历史状态，当前M2结果见后文：M2 代表病例/重复运行和 M3 医生独立盲审尚未开展。LLM reviewer 为自动筛查，永远不产生 clinical approval。PubMed 当前只读取摘要，不能替代关键剂量的适当原文；说明书只登记选定实际读取段落。受控外部词表、缺失发表日期、本地指南选择/文本质量及本地读取耗尽预算会限制证据覆盖。单一指南内部也可能命中其他分子背景段落，来源选择不等于患者适用性，须结合真实运行逐项汇报；不得用“适配器已存在”冒充服务 live 成功或医学正确。


## 连续实施 Phase 1：P/E 来源 Schema 收敛（2026-11-30）

基准 `4cb1c5c357c1e1bbc24d67e9a99e9b1e4108ef2f`；用户本轮已授权进入 M2，覆盖上文各历史阶段“不开展 M2”的限制。尚未完成的真实步骤只在实际结束后记录，不把代码测试写作临床验收。

删除生成阶段 F 跨对象依赖、章节预判 A ID 和相关校验。PatientFactDraft 不带 ID；Action/Section 直接绑定原始 P，外部证据仍绑定 E。Python 为有效当前稿分配 F/A，修订不维护上一稿身份。完整默认报告的原文集合同时覆盖 facts、warnings、actions、sections，避免新直接来源被 Renderer 漏掉。行动按 domain 放入局部、系统、支持或随访章节；技术 hash/证据原文置于科研附录。

Prepare、Synthesize、Revise 和 Review 的来源完整性纳入同一 StructuredLLM 验证边界；每阶段的 Schema、输出截断和来源错误共用最多一次结构重试（最多2次实际请求），不加第三次。具体错误返回模型，不猜测不存在的来源。原始 provider 响应和每次失败/成功候选保存为内部诊断文件，来源错误候选不能成为临床稿。临床重审仍仅一次，hash 相同稿不重审；有效新稿将前次重大 findings 一同交给 reviewer。

压缩 Synthesize/Revise 指令和重复 Prepare 字段，不删除十章、临床状态、治疗方向/时序/分支、参数来源、药学前提或待补资料。没有新增生成模型、专科 Agent、兼容层或 Claim Identity。针对性回归检查 P 直引、domain 渲染、具体来源错误的一次修复和混合结构/引用错误共享一次额度；现有全部 V10 测试一并执行。现有与针对性 V10 工程测试共 **80 项通过，1.52s，退出码 0**。生产 `pipeline.py + review.py` 从 1,256 降为 1,216 行；这只说明删除了部分关系维护逻辑，不代表临床能力验收。完成一次独立上下文有界生产代码复核，未发现新增 P0/P1 阻断问题；此结论不是医学验收。冻结运行源码 fingerprint：`c807998a0c9dc3374723ac21602e86de2c1a2436241bde72e7cf81dfeb0b31f8`。

## 连续实施 Phase 2：M1 复验与固定证据对照

Phase 1 运行提交 `aa2c816d7f8fbc05924b35335121a065ffe1c5da`，源码 fingerprint `c807998a0c9dc3374723ac21602e86de2c1a2436241bde72e7cf81dfeb0b31f8`。M1 沿用原脱敏输入 hash `cbf26611836c4c19e82897e2d60e5390c6e75949790126e770ec0edad92757f4`，已确认是 Set-1/Case2。时间字段仍 null/null，模型 deepseek-v4.1-flash/low、temperature0、16000输出、150s/600s、8请求/20工具/250k输入均不变。本轮仅一次 M1 全链路，没有针对其结果改 prompt 或重跑。

M1 run `20261129T170045_df3f0e8ac432`：实际6请求、18工具、430.756s；Prepare/Synthesize 各一次，首次 Review 到16000 length，使用既有一次结构重试后审核成功，Revise/Re-review各一次。输入98,702、输出63,056、reasoning45,744 tokens，usage均为真实返回。选定稿9facts/8actions/10sections，来源关联有效，`draft_evaluable=true`、`draft_review_available=true`。科研HTML字节 SHA-256 `1dadf75e921a613b0d90a78aa7bfbd1702983a0d820a935eb413a51106cb8140`。

18工具为目录1、指南搜索4、指南读取9、PubMed搜索2/摘要读取2；13条E（9指南/4摘要），实际工具失败0，三次补读读取前复用，不增加预算。label/OncoKB没有实际计划，不以“已启用”冒称获得这些来源。

初审1 major适用性、2 minor及表示minor；一次修订后仍有1 major适用性、2 minor及表示minor。重大意见涉及同一证据中的条件性治疗分支未在结构化行动完整体现；这是自动筛查意见，需结合患者背景与来源由独立医生裁决。重审另列影像时间归属不确定和随访证据语义不匹配；没有把表示minor作为临床重大错误。默认为`partial / unresolved_material_findings`、actions=[]、decision_report_available=false、clinical_approval=false、退出码2。初稿、修订稿、对应两次审核、原始候选及真实响应均仅本地保留。

固定证据对照与M2的实际结果见 `PILOT_EVALUATION.md`，以完整预登记运行分母统计；不会将本例受限状态作为停止M2的理由。


Phase 2 两次固定证据实验已执行并停止：Flash以2请求、0工具、132.035s生成8facts/7actions/10sections，输入30,403/输出18,158 tokens，审核2major/1minor，默认受限且科研稿可读；Pro-0813只有1次Synthesize请求，150.050s总期限超时，无响应usage/有效草稿/Review，不把未知tokens写0，不再探测重跑。同一旧Prepare/14E/输入/时点已在实验前冻结；M2继续固定Flash，没有模型路由或临床强弱结论。此阶段共3次实验（1完整+2固定证据），计9次实际模型请求；其中文本/语义评价只可针对实际取得的两份完整稿。

## 连续实施 Phase 3：M2冻结代表病例（全部8次完成）

冻结执行提交 `06b6509968fbc09f3554edd857ae380a8f23a510`（与Phase 1生产源码完全相同），fingerprint仍为`c807998a0c9dc3374723ac21602e86de2c1a2436241bde72e7cf81dfeb0b31f8`。锁定Set-1/Case8三次与Set-2/Case19、20、21、38、37各一次，所有原始/去标识输入hash逐一验证，六例临床字段未被去标识处理改写。每例独立provider/Registry/预算，不复用模型生成结果；冻结期间无代码/prompt/配置变更。全部8次结束后执行冻结校验成功，未停止或退款任何失败槽。

8次中7次取得有效完整草稿及`draft_review.html`；4次默认完整（Case8前两次、Case20、Case37），其余默认事实/受限版。Case37外部失败使execution=partial、exit2，不能因decision_report_available=true计为完整工程成功；其余三个默认完整run exit0。6独立病例首次运行5/6有完整稿，3/6默认完整。M1、模型诊断及Case8重复不额外算独立病例。

M2实际32模型请求、119工具、已知输入503,480/输出353,772 tokens，Case19失败请求usage未知。Case19本地两个query使用不存在的目录ID，已读7条E后综合出现RemoteProtocolError，无有效稿；Case21三个目录ID错误，仍取得1条真实说明书，生成并修订完整稿后留一项重大遗漏；Case38/37部分外部连接失败，保留有用本地证据。Case8第三次修订被请求前UTF-8保守上界阻止，无第4次实际请求。没有连续修补或重跑这些病例。

所有11实验的逐运行表、来源类型、失败类别、分母和使用量在`PILOT_EVALUATION.md`及本地`evaluation/final_metrics.private.json`。全11实际41请求、137工具，已知输入632,585/输出434,986，2请求usage未知。未返回usage不是0token或0费用。两次length分别在M1 Review和Case21 Synthesize，共享既有结构重试恢复，没有第三次结构请求。

计时如实保留：Case19日历起止1003.544s，进程monotonic仅78.875s，差924.669s，根因未核实，不声称日历满足600s。其他运行两种时间近乎一致；具体表列明该异常。未因计时或单例失败追加任何真实实验。

## Phase 4：唯一跨病例全局最小修正（M2结束后，未live复验）

共同可复现根因已在Case19/21保存响应和目录原文中核实：Prepare输出`doctor_*_pNNN`时省去了真实目录ID末尾摘要，合计5条本地query含7个不同未知ID；Prepare只校验P，未校验目录membership，直到search才整条拒绝。两例不是医学无证据，也不是同一个provider错误。前缀相似性仅用于离线诊断，不作为自动纠错或别名规则。

只在`pipeline.py::_prepare.validate_sources`新增7行：将query.corpus_ids与实际传入目录精确集合比较，unknown以具体错误交既有一次结构重试；重复非法响应则使用原有准备降级，不向检索发送无效ID。没有增加调用点/预算/轮数，没有猜ID、兼容映射、按病例query规则或新的retrieval Agent；未改检索排序、临床审核或发布逻辑。本次删除0行，修改仅目录完整性校验和对应回归。

针对性synthetic分别验证一次重试纠正和两次仍非法时降级；用两例已保存真实Prepare响应进行离线重放，均在既有2次结构尝试内识别并阻止无效query，**0新真实请求/0新工具**。全部V10工程测试 **82项通过，1.49s，exit0**；对新增7行完成一次极窄独立复核，无P0/P1阻断，未扩大审计或病例运行。

补丁后源码 fingerprint `84c98cdd519c901e5fe646fd0880221043b1fcc7dc74ac88bbcd7995b7e60e1e`。本轮11次真实实验全部对应补丁前`c807998a...`，历史数据和产物未改写，**补丁尚未live验证**。本轮实验上限已用尽，不为验证补丁追加病例重跑或自主开始新一轮架构工作。


## Phase 5–6：科研审阅包、离线评价与交付

本地固定入口：`workspace/traces/v10_pilot/evaluation/physician_review_package_final/index.private.html`；9份实际完整科研HTML、同次P/E原文附录、单独初审/重审findings、实际版本JSON、默认报告及七维空白医生表，11次尝试全部列入索引。无稿的Pro/Case19未伪造科研报告。140个包文件hash已逐个核对，草稿/审核/科研HTML身份一致；index字节hash `0c3ce6b9b3ae8be0de13f4afc7649f4071ae5aa5742b063dbeb55e3bcdf3ec89`。打包0新模型/0新检索。

原科研HTML忠实保留冻结产物。独立复核发现少量技术检索错误字符串重复进入原主文，故另提供`evaluation/clinical_reading_views/index.html`：9份确定性阅读副本，将已记录失败的16处精确诊断串移至来源技术附录，query及临床内容保留，原报告/草稿/审核不改。处理前后hash与逐项移位记录独立保存；不是新临床稿、不重审、不新增runtime补丁。全部视图均标AI研究草稿、未批准、不可执行。

按预登记七维流程，对有稿病例及Case8三次完成本地preliminary来源对照：基础事实、时序、当前用药、适用人群和行动支持仍有重要不稳定；自动reviewer有患者状态推断及修复引用误述，不能以major/minor数量定医学优劣。Case19无稿维度未评估；Pro无稿不具备强模型内容对照条件；M1和诊断使用不同E池的结果不混作仅换模型配对。没有把七维评价接入运行路由或生成综合分。

现存V9按本地索引整理，不重新运行。Case8等原始来源hash可追溯，但V10执行为身份去除副本，不冒称严格相同字节输入；Case37历史V9输入hash缺失，非配对。Case8 V9有更具体的部分系统/药学前提，也有可直接核实的总量/分次算术和跨药来源外推问题；V10工程调用显著减少，但内容时点、优先级、引用支持仍不稳定，不能据效率或自动状态宣称V10临床更优。实际来源锚点及一页对照仅本地。

最终文档`PILOT_EVALUATION.md`提供全部11逐运行数据、成功比例、失败taxonomy、三个后续方向、版本区别与已知限制。真实输入/报告/完整响应/原始临床文字/API key均不提交GitHub。所有工作在原最小顺序链内完成，没有新增模型路由、仲裁、多轮修订、专科返源、Claim Identity、分数或Gate；本轮实验额度用尽后不再自主开启下一轮重建。

提交序列：Phase 1 `aa2c816d7f8fbc05924b35335121a065ffe1c5da`；Phase 2 `06b6509968fbc09f3554edd857ae380a8f23a510`（也是M2执行冻结HEAD）；M2结果 `d63a257968340fe3db0ebf20aa493389a46efd76`；唯一全局小修 `4bb2a65005fdf3bd70cdf680a338b459a55ce252`。最后交付提交只补文档，完整SHA在交付消息提供。**M2初步运行完成，M3材料准备完成，医生验收仍未实施。**
