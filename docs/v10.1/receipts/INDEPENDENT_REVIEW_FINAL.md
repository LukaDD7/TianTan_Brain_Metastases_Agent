# V10.1 最终只读独立对抗审查

本轮未沿用第一轮结论，未修改文件、未访问网络、未启动在线工作流。审查严格区分当前源码、两次历史运行快照和离线验证结果。

## 一、证据层级与总结论

- 当前源码指纹：`4e630c5d7fa766025a4b63f9c1cc92c67b0f255193244f837d19d3e8319eb23c`
- 第一次真实运行：`417c546fefcd6824d2d378edb33b5ce1390973b4cee33c7aaefeb80397e3cdee`
- 第二次真实运行：`0ba5543095cb287bb184b27be93094ad433f496d94653ff0b6abdd1554b683b7`
- 三者均不同。两次运行虽记录相同 commit `6565f069...`，但实际是不同未提交源码快照，不能把当前修复反写为历史运行结果。

**结论：**

- 审查范围内未发现可证实的 P0；这不是对“不存在任何 P0”的证明。
- 两次真实 Boyue 运行均未形成有效主席稿，Evidence Auditor 均未执行，最终报告均为 `incomplete`、`decision=None`、`clinical_approval=False`。
- 当前运行后修复有多项离线证据，但当前源码的真实 Boyue 全流程为 **NOT RUN**。
- 当前仍存在两项明确 P1 语义/容量缺口和一项 P1 药学条目接纳缺口，以及两项 P2。
- 不背书任何临床有效性；所有临床内容均为 **REQUIRES CLINICAL REVIEW**。

历史产物根路径：

- `R1 = workspace/traces/v10_1_real_synthetic_e2e/20261203T100446_ff6c529237b5`
- `R2 = workspace/traces/v10_1_real_synthetic_e2e_second/20261203T102644_a470c819e9f7`

## 二、P1：当前仍未修复

### P1-1 必需下游输入预留与当前派发口径不一致

**状态：NOT IMPLEMENTED**

代码：

- `mdt_v10_multi/budget.py:125-129`：governed 单请求上下文可扩大至约 `131072-32768=98304` tokens。
- `mdt_v10_multi/budget.py:383-389`：实际上下文按 UTF-8 bytes/4+1024 估算，但下游仍使用旧 `LIMITS` 的 16k–48k。
- `mdt_v10_multi/budget.py:626-672`：当前派发按实际 estimated input 扣账。

离线反例：

1. 设置输入总 cap 50,000、恢复池 0、单请求输出 512。
2. Prepare 和 Primary Oncology 各以 estimated input 20,000 被接纳；Provider 实报输入各 6,000，均未超过其上下文估算 6,024。
3. 两次结算后已用 12,000，但系统始终只给必需 Imaging 预留 24,000。
4. 随后 Imaging estimated input 40,000 被拒绝，短缺 2,000。

这会让本应为必需下游保留的容量被前序合法请求消耗。它是**失败关闭**，未造成超发或安全放行，因此不定为 P0。

最小修复：

- 统一预检、下游预留和实际派发的输入单位与上限口径。
- 若采用保守最大预留，应同步调整 preflight；容量不足时必须在首个 POST 前报告不可行，而不是中途耗尽。
- 增加“多个已结算上游请求后，大输入必需下游仍可派发”的回归测试。

### P1-2 空治疗 episode 可使 Primary Oncology 被判为 completed

**状态：NOT IMPLEMENTED；真实内容 REQUIRES CLINICAL REVIEW**

代码：

- `mdt_v10_multi/models.py:178-190`：`TreatmentEpisode` 除 `p_refs` 外全部可为空。
- `mdt_v10_multi/models.py:253-262`：当前只检查 `specialty_details.model_dump(exclude_defaults=True)` 是否非空。

真实证据：

- `R2/roles/primary_oncology/output.json`
- 共 **32 个 episodes，其中 24 个**没有治疗线次、成分、给药日期、反应或停止原因，只有 `p_refs`，仍被标为 `completed`。

当前源码最小离线复现：

```python
{'specialty_details': {'episodes': [{'p_refs': ['P0001']}]}}
```

被当前 `CandidateRecovery` 接纳为 `completed`。

最小修复：

- 对 `TreatmentEpisode` 增加字段级业务校验：至少存在治疗线次、成分、实际给药日期、反应或停止原因中的一项，否则不能作为治疗 episode。
- `SpecialistAssessment` 应检查专科字段的实际临床内容，而不是任意非默认容器。
- 保留第一次 Imaging 那种有完整 lesion 内容的合法修复路径，并增加空 episode、重复 episode 回归。

### P1-3 “未记录的信息类别”可被接纳为药物并生成药学核对目标

**状态：NOT IMPLEMENTED；真实内容 REQUIRES CLINICAL REVIEW**

代码：

- `mdt_v10_multi/pharmacy.py:73-102`：`collect_targets()` 对 reconciled medications 直接建立 `actual_medication`。
- `mdt_v10_multi/pharmacy.py:124-140`：新增药学条目可继续补充为正式 targets。
- 当前没有验证 component 是否真是一个药物/成分，而非“缺失信息”类别。

真实证据：

- `R1/roles/oncology_pharmacy/output.json`
- 第一次运行产生 15 个 reconciled medications，其中包含“未记录的合并用药”“疗效与毒性评估记录”“费用与可及性偏好”等非药物条目，并生成对应药学核对目标。

当前源码离线复现中，`未记录的合并用药（待补充用药史）` 被接纳为 completed，并生成 `actual_medications/0`。

最小修复：

- 在建立药学 target 前区分真实药物暴露与缺失信息；后者进入 `limitations/decision_gaps`。
- 不应只扩展 `identified_name()` 字符串黑名单，因为该函数不能替代条目类型校验。
- 对无法确定名称的真实暴露，可保留“未知药物”记录，但不能把整类未提供信息伪装成一种药。

## 三、P2：过度保守与可追溯性缺口

### P2-1 条件修订仍被重复预留，可能错误跳过 revise/re_review

**状态：NOT IMPLEMENTED**

代码：

- `mdt_v10_multi/budget.py:593-600`：`can_reserve()` 把条件阶段放入 downstream，同时保留完整 recovery。
- `mdt_v10_multi/budget.py:759-763`：真正派发时这些阶段又消耗 recovery。

离线反例：

- 输出 cap 1,536、每请求 512、恢复池 2。
- `can_reserve(('revise','re_review'))` 返回 `False`。
- 但按真实顺序先派发 revise、再派发 re_review，两次均被容量门接纳。

影响是少放行、跳过可能有益的修订，不是超发。时间预留也存在类似的重复保守计算。

最小修复：按实际顺序模拟条件阶段逐个消耗恢复池，而不是同时计入 downstream 和完整 recovery。

### P2-2 未提交源码只有聚合指纹，不能由运行目录重建精确快照

**状态：NOT IMPLEMENTED**

- `mdt_v10_multi/pipeline.py:63-67` 计算聚合源码指纹。
- 两份 `run_manifest.json` 只保存聚合 `source_sha256` 和 commit，没有逐文件哈希清单或源码归档。
- 因两次真实运行均为未提交快照，相同 commit 不能用于重建各自代码。

最小修复：正式验收使用干净提交；或保存不含秘密的逐文件哈希及授权源码快照/diff。现有产物内部一致性不受此项影响，但精确复现能力有限。

## 四、历史失败与运行后修复核验

### Provider 入口绕过

**状态：IMPLEMENTED BUT NOT FULLY VERIFIED；当前在线 NOT RUN**

- `mdt_v10_multi/pipeline.py:116-130` 要求 Boyue 必须使用 StageBoyue；其他替身必须 `provider='fake'` 且 `test_only=True`。
- `Run.__init__` 在 `pipeline.py:146-161` 校验，`run_mdt` 在 `pipeline.py:870-878` 再校验。
- CLI 与真实验收脚本均进入 `run_mdt`，未发现第三条实际运行绕过入口。
- 当前离线测试覆盖自定义 Provider 和直接 `Run` 拒绝。

### 第一次 Imaging 的旧 validator 拒收

**状态：IMPLEMENTED BUT NOT FULLY VERIFIED**

- 第一次第二答是完整合法 JSON，因旧规则不把 `specialty_details` 视为内容而失败。
- 当前固定答复离线重放结果：`completed`、4 个 lesions，原 statement 未改变。
- 这只能证明该旧拒收含程序缺陷及当前固定答复可结构接纳；不能证明临床正确、其他专科均已修复或当前代码已在线通过。
- 同项修复存在上述 P1-2 过宽接纳问题。

### 第二次 Prepare 恢复池重复计算

**状态：IMPLEMENTED BUT NOT FULLY VERIFIED**

历史事实：

- 首答真实完成，3453/8578 tokens。
- 本地只发现 `evidence_tasks/4/fallback_terms` 问题。
- 已生成只含 `edit_1` 的修复 Schema 和完整 previous candidate。
- 第二次 POST 前被旧预算公式拒绝，没有第二个 Provider 响应。

当前修复：

- `mdt_v10_multi/budget.py:391-397` 在消耗恢复时先扣本次 additional。
- `budget.py:626-672` 的逻辑恢复和物理 retry 均走该口径。
- 离线边界：cap 512 时恢复请求恰好允许；cap 511 时以超 1 token 拒绝。
- 完整逻辑 regeneration 在总输出恰好 1,024 时允许。
- 第二次真实运行本身没有验证此修复。

### TLS 释放、重复结算与不确定结果

**状态：IMPLEMENTED BUT NOT FULLY VERIFIED**

- `mdt_v10_multi/transport.py:249-262` 清理派发前失败。
- `mdt_v10_multi/budget.py:674-717` 过滤 released、识别 confirmed prewrite unsent、拒绝重复 logical settle。
- 第二次 Molecular 历史 attempt 为 `CONNECTED`、无 `REQUEST_WRITING`、TLS、unknown=false；当前离线结算重放释放为 `(0,0,0)`。
- 写后 TLS 和 ReadTimeout 均继续保留 `(1,100,512)` 的保守占用。
- release→settle 未复活占用；重复 release 无副作用；重复 settle 抛出 `RuntimeError`。
- 当前代码的并发物理预留测试通过。

以上均未在当前源码上做真实网络复验。

### Provider 截断和模型契约失败不是已修复的工程闭环

**历史事实：VERIFIED；当前在线：NOT RUN**

- 第一次 Chair：唯一真实响应 `finish_reason='length'`、输出 32,768、JSON 不完整；第二次逻辑恢复未派发。
- 第二次 Chair：首答同样 32,768 length；第二答完整返回 3,163 output，但没有 sourced actions，也没有 `no_action_reason`，被本地拒绝。
- 第二次 Neurosurgery 第二答和 Radiation 首答也达到 32,768 length。
- 这些分别属于 Provider 截断、32,768 配置上限和模型语义/契约质量，不能混写成预算程序故障。

第二次 Imaging 的 `E0001/E0002` 在 `R2/sources/evidence.json` 中真实存在，不是虚构编号；但其 1,286 字重复陈述、Primary 空 episodes、Radiation 重复结束语等仍说明结构通过不代表语义通过。

## 五、请求链、接口和最终安全出口

### 历史产物内部绑定

**状态：VERIFIED（仅限已检查字段）**

独立逐请求核对两次原始产物，未发现不一致：

- provider body 的 system/user 与保存 prompt 一致；
- body Schema、request Schema、max_tokens、logical ID、forced function 一致；
- prompt/schema/request/response/output/report 哈希一致；
- Provider usage、finish reason、completion ID 与逻辑调用一致；
- 下游 specialist output hashes 与上游 record 一致；
- 两次运行无 logical ID 或 completion ID 交叉复用；
- Chair 可见的失败专科均明确标为 failed、opinion=null。

第一次为 14 logical/14 physical/14 个 HTTP 200；第二次为 11 logical/11 physical，其中 10 个 HTTP 200、1 个 TLS。

### 模型接口

**状态：VERIFIED（本次真实请求范围）**

- `contract.py`、`interface.py`、`recovery.py` 使用请求内 P/E/F/RX、`target_id`、`action_key`。
- 未发现模型 Schema 或 prompt 要求复制 execution ID、run ID、存储绝对路径或内部数组下标。
- 第二次 Prepare 的 `edit_1` 是 runtime 映射的限定修复字段，不属于内部 ID 泄漏。

### 最终审核配对和安全出口

**当前实现：IMPLEMENTED BUT NOT FULLY VERIFIED；真实在线闭环：NOT RUN**

- `mdt_v10_multi/pipeline.py:687-700` 校验 run、draft、review digest 和已完成调用。
- `pipeline.py:702-811` 在不完整、未独审或有重要问题时限制默认报告。
- 两份默认 `report.json` 均未放出综合行动，且清除专科详细意见；原始问题内容只留在授权 `drafts/research_review.json`。
- 但两次都没有主席稿和独审，故完整 MDT、修订—重审配对及临床发布闭环均未真实走通。

## 六、实际执行的当前离线验证

执行：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. \
/opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q -p no:cacheprovider \
  mdt_v10_multi/tests/test_budget_governor.py \
  mdt_v10_multi/tests/test_transport.py \
  mdt_v10_multi/tests/test_semantic_contract.py
```

结果：**98 passed in 7.49s**。

另以纯内存/临时目录和合成 usage 完成恢复边界、条件阶段、下游容量、TLS、ReadTimeout、重复结算及语义最小反例；所有 HTTP 测试均为 mock，未联网。未运行当前源码的真实 Boyue 工作流，也未重新运行全项目测试。

最终状态：

- 历史产物内部结构链：**VERIFIED**
- 当前运行后修复在线验证：**NOT RUN**
- 完整主席—独审在线闭环：**NOT RUN**
- 临床有效性：**REQUIRES CLINICAL REVIEW**
- 真实货币成本：**UNKNOWN**
- 本轮文件修改：无；现有未提交工作树保持原状。