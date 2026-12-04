# Chair 字段责任矩阵

## 1. 原则与现状

**VERIFIED：** 当前接口已经做了一些表示分离：模型使用 request-local `action_key/action_refs`，Runtime 转正式 action ID；S adoption 可避免抄写上游状态和时间线（`contract.py:85-96,219-238`；`recovery.py:319-392`）。因此不能误称模型仍在维护正式内部 ID 或数组下标。

剩余问题是：Chair 仍在同一事务中重复承担事实整理、证据引用、临床决策、时序图和专科处置台账。下表区分四种责任：

- **Specialist：** 提供原始事实的专科解释、独立判断、候选行动和必要来源。
- **Chair：** 跨专科临床综合、取舍、真实分歧、整体行动和依赖。
- **Runtime：** 身份、快照、状态机、形式绑定、完整性、可定位隔离和对象装配。
- **Evidence Auditor：** 独立发现临床/来源问题并触发修订；不替 Chair 生成决策稿。

## 2. 顶层字段逐项矩阵

| 当前字段 | 当前模型任务 | 任务性质与问题 | 建议责任方 | 字段级重构提案 | 验证重点 |
|---|---|---|---|---|---|
| `current_status` | 至少一项；可写 `statement+p_refs/e_refs` 或 S adoption | 临床综合必要，但重抄患者状态不必要 | Chair 写真正跨来源综合；Runtime 水合 adoption | 默认采纳少量必要 S；仅当没有单一 S 能表达整体判断时写新 assessment。不要把所有患者事实重抄一遍 | 至少一个整体判断； adoption 原文/日期/来源不变；新综合的来源可审计 |
| `timeline` | PatientFinding 或 S adoption | 日期和事实管理主要是上游；临床时间关系可能影响决策 | 上游提供 dated candidates；Chair 只选决策相关项或修正真实异常；Runtime 绑定 | 默认不生成完整时间线；候选时间线由上游形成。只有无法直接采纳时才新增/修正，并说明原因 | 影像对照、治疗暴露、疗效日期、精度、比较目标不丢；既往与拟议不混淆 |
| `actions` | 生成整体 MDT 行动及完整执行属性 | Chair 核心，但混入引用和药学执行对象 | Chair 负责行动语义；Runtime 身份/装配；Pharmacy/Auditor 核对 | 保留 action/rationale/kind/intent/priority/prerequisites/risks/alternatives；减少重复引用与内部状态，不允许程序创造行动 | 有行动或合理 no-action；正文充分；条件分支和替代方案保留 |
| `sequence` | statement + P/E + action_refs | 临床顺序必要；重复证据和长 statement 不必要 | Chair 表达依赖/条件；Runtime 校验图和绑定 | 改为 action refs + 临床 timing/trigger/dependency；删除 P/E 和重复 statement，或仅保留极短条件说明 | 每个 ref 指向有效 action；无环/孤立关系按明确规则处理；与行动条件一致 |
| `specialist_differences` | statement + P/E + roles | 真实分歧属 Chair；为覆盖而制造分歧和重复引用不必要 | Chair 识别冲突及决策影响；Runtime 从相关 S 绑定来源 | 仅记录影响当前决策的冲突；用相关 S targets/roles + conflict + decision impact + affected actions，去掉独立 P/E 抄写 | 无分歧时允许空；缺席专科不生成冲突；分歧与 disposition/action 一致 |
| `specialist_dispositions` | statement + P/E + target + disposition | 专科整合属 Chair；重复 P/E 不必要；覆盖规则可能诱导形式主义 | Chair 选择具体 S 和处置；Runtime 继承 target 来源并校验覆盖 | 最小字段为 target/disposition/rationale，conditional/correct/decline/no_effect 时 rationale 必填；移除 P/E，必要时允许显式补充新综合来源 | 每个完成且有独立判断的专科得到处理；不是按 disposition 总数通过；缺席专科不要求 |
| `decision_gaps` | 缺口、意义、获取、责任方、分支、action refs | 属 Chair 临床决策协调 | Chair；Runtime 绑定 action refs | 基本保留，避免与 uncertainties/current_status 重复 | 缺口说明会改变哪个行动/分支；责任和获取方式明确 |
| `uncertainties` | 任意字符串列表 | 临床不确定性必要，但与 gaps/status/rationale 语义重叠 | Chair；Runtime 只做去重和退化检测 | 只保留会改变决策且未在 gap/action 中表达的不确定性；否则合并 | 不把每处限制都重复三遍；不遗漏证据适用性 |
| `no_action_reason` | 与 actions 同时显式出现，空行动时给理由 | 必要互斥语义 | Chair；Runtime 校验 | 保留 `actions=[]` 时的完整理由；有行动时为 null | 不用空数组逃避任务；理由正文充分且不带虚假批准 |

## 3. `MDTAction` 嵌套字段责任

| 字段 | Chair 是否必须表达 | Runtime/其他角色职责 | 建议 |
|---|---|---|---|
| `action` | 是 | 不得补写 | 保留完整目标与操作；单字仍拒绝 |
| `rationale` | 是 | 可检查充分性，不判断临床正确 | 保留可理解的取舍依据 |
| `kind` | 是 | 校验枚举 | 保留，便于路由和药学适用范围 |
| `intent` | 是 | 校验与条件一致性 | 保留 consider/conditional/defer/avoid 的临床语义 |
| `priority` | 是 | 不自行推断首选 | 保留 preferred/alternative/supporting |
| `prerequisites` | 是 | 与 sequence/gaps 做一致性检查 | 保留真正执行前提 |
| `risks` | 是 | 检测异常重复和过长列表 | 保留重要风险；D2 证明需要循环防护，但不能限制合理多项风险 |
| `alternatives` | 是，如存在 | 不自动创造替代方案 | 保留条件路径 |
| `p_refs/e_refs` | 仅新综合可能需要 | 可继承明确 S target 的来源；无法可靠绑定时交 Auditor | 不再让每个 sequence/disposition 重复填写；行动来源采用最小、可审计的 basis，禁止文本相似度猜测 |
| `components` | 拟议药物时需要 | Pharmacy 核对实际用药和成分 | 保留通用成分、已知途径/制剂；成分待定写缺口 |
| `procedure` / `pharmacy_procedure` | 操作行动时需要 | Pharmacy 核对围操作风险 | 合并语义视图，Chair 不维护审核状态 |
| `pharmacy_conditions` | 有重大临床安全条件时需要 | Pharmacy/Auditor 独立核对 | 普通复阅、资料调取和一般会诊不填 |
| `parameters` | 仅有 E 支持的执行数值时需要 | Runtime 校验 E；Auditor 查适用性 | 保留 name/value/unit/conditions；历史数值留在事实/时间线 |
| `action_key` | 仅在需要被时序/缺口引用时 | Runtime 唯一性检查并分配正式 action ID | 作为 request-local 语义标签可保留；不是正式身份 |
| `pharmacy_change` | 只有重大安全条件变化时 | Pharmacy/Runtime 匹配 target/check；Auditor 定状态 | Chair 表达临床变化，不填写 match 或 review status |

## 4. 输入对象责任矩阵

| 对象 | 上游/Runtime 必须完成 | Chair 不可替代的任务 | 不应再要求 Chair 做的事 |
|---|---|---|---|
| P 患者事实 | 提取、去重、原文、日期和来源快照 | 理解其临床意义、矛盾和决策影响 | 重新提取或分类 P，重抄所有事实 |
| E 外部证据 | 实际读取窗口、locator、适用性元数据和合法 ID | 判断证据是否足以改变行动及其限制 | 重建 E 对象、复制 locator、重复摘录 |
| S 专科条目 | 分配 request-local S，保存原文和角色状态 | 采纳、条件采纳、纠正、不采纳或说明 no-effect | 维护 S 编号、内部路径和完整对象关系 |
| Specialist opinion | 完成本科判断、条件、风险、候选行动和分歧 | 跨专科整合和解决冲突 | 把缺席专科写成否定意见 |
| Pharmacy targets/checks | 确定实际核对范围、绑定和状态 | 在整体决策中保留重大药学条件 | 重做药物对账或填写审核通过状态 |
| Action identity | Runtime 分配正式 ID 和维护 revision identity | Chair 表达真实临床依赖 | 维护数组下标、正式 ID 或 hash |
| Readiness | Runtime 确定性检查组件完成与交接完整性 | Chair 在允许的模式内综合 | Chair 自行宣布 Final ready |
| Auditor findings | Auditor 独立发现问题，Runtime 配对稿件与审核 | Chair 在修订时作临床回应 | Auditor 或 Runtime 代写 Chair 决策 |

## 5. 建议的最小语义契约

**PROPOSED：** 以下是责任边界，不是本轮已实施 Schema：

```text
OverallAssessment
  statement | adopted_specialist_judgment

SpecialistDisposition
  target: S
  disposition: adopt | conditional | correct | decline | no_effect
  rationale: clinically required for non-plain-adoption

MDTAction
  action, rationale, kind, intent, priority
  prerequisites, risks, alternatives
  optional local_key for references
  optional treatment/procedure/safety details
  basis: only the minimum explicit source support not derivable from a selected S

ActionCoordination
  action_keys
  timing_or_trigger
  depends_on

SpecialistDifference
  involved_S_or_roles
  conflict
  decision_impact
  affected_action_keys

DecisionGap
  missing_information, why_it_matters, how_to_obtain
  responsible_specialty, decision_branch, affected_action_keys

no_action_reason
```

`timeline` 和独立 `uncertainties` 不必继续作为强制平行台账：前者默认使用上游候选，后者只保留未在其他对象表达且会改变决策的不确定性。是否完全删除字段需兼容性实验，不在本轮擅自定案。

## 6. Binding 边界

1. **可确定性完成：** S adoption 水合；action key 到正式 ID；action refs 图校验；target 自带 P/E 的继承；药房 target/check 匹配；快照、hash、revision 和隔离状态。
2. **不能可靠自动完成：** 一个跨专科新行动究竟由哪些证据支持；纠正某专科后哪些原结论仍有效；真正分歧是否影响行动。这些必须由 Chair 表达，或由 Auditor/人工保留为未确认，不得用文本相似度伪造。
3. **局部失败：** 缺 target 或 action ref 的条目可隔离；不得丢弃其他有效行动。若缺失的是整稿核心临床判断，则整稿不得接纳。
4. **Provisional/Final：** 绑定成功不改变 readiness；缺失必需专科时仍不能发布 Final。

## 7. 最小验证门槛

新契约只有在以下检查分别通过后才能进入真实组件实验：

- **Schema：** required、枚举、互斥和实际 Provider Function Schema 一致。
- **Runtime：** 非法 S/action ref、重复 key、非目标字段修改、跨请求引用均正确拒绝或隔离。
- **内容：** action/rationale/disposition 无单字、占位符和循环；合理短中文表达不被统一长度规则误杀。
- **专科整合：** 按实际完成且有独立判断的专科评价，不按 disposition 总数评价。
- **来源：** adoption 不丢原文；继承关系可解释；无法绑定的新综合保持未确认。
- **时序：** sequence 与 action prerequisites/decision gaps 一致。
- **安全：** Provisional、Readiness、Auditor 和发布状态不被接口简化绕过。

以上新接口真实 Provider 效果均为 **NOT RUN**。
