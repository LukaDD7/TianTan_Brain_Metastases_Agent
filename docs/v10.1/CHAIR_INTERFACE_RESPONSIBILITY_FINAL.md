# V10.1 Chair 接口职责

**VERIFIED** 语义首答及其定点修复的工具参数移除了 `basis_refs`、P/E 引用数组、结构化执行参数和药学核对字段。Chair 提交整体判断、专科意见处置、MDT 行动与未决问题。其第五个顶层字段 `no_action_reason` 用于明确无行动结论。Runtime 保留病历时间线和已有来源关系，分配正式行动 ID，并组装 `MDTDraft`。这证明了接口责任减少。认知负担的改善属于 **INFERRED**，模型输出的可靠性由 B/C 回执评价。[首答 Schema](../../mdt_v10_multi/chair_schema.py) · [动态工具契约](../../mdt_v10_multi/contract.py) · [Chair Prompt](../../mdt_v10_multi/prompts/orchestrator.md)

| 字段 | 本轮语义首答 | 归属与约束 |
| --- | --- | --- |
| `basis_refs` | 删除 | 病历和证据可供 Chair 阅读。精确采纳的原有来源由 Runtime 继承。新陈述的来源关系由 Evidence Auditor 独立核对。 |
| `judgment_key` | 保留 | Runtime 把请求局部编号附在独立专科判断旁。每个已完成且有独立判断的专科至少处置一项有决策意义的判断。分歧可链接另一专科的判断。 |
| `adopt_judgment_key` | 可选采纳分支 | 仅当本次有可采纳的上游行动时提供该分支。选择其一即采纳完整行动，含已记录的临床条件、P/E 和参数级证据。更改临床内容时填写新行动。 |
| `action_key` 与 `depends_on` | 保留 | Chair 为行动给出简短局部名称，按需填写真实依赖和 `coordination`。未决问题可关联具体行动。Runtime 分配 `A1` 等正式 ID，并用正式引用组装时序。 |
| `pharmacy_conditions` 与 `pharmacy_change` | 删除 | Chair 用临床理由、前提、风险及备选表达意图。Pharmacy 负责用药核对、药学条件和变更复核。Runtime 从新药物成分或操作目标建立增量核对对象。 |
| `parameters` | 删除 | 专科建立结构化执行参数及其具体依据。Runtime 随精确采纳继承原有参数。Chair 自拟行动保留治疗意图，执行参数由相应专科核实。 |

单一有序列表可以表达线性先后。存在并行检查、分支和多个前提共同触发行动时，列表位置无法表达具体依赖。当前接口选用局部名称加可空依赖数组，保留非线性关系。Runtime 验证未知键、重复键、自依赖和循环。定点修复使用原请求的专科判断词表。行动隔离同时移除依赖该行动的下游条目，并保留独立行动和原答。[组装与依赖检查](../../mdt_v10_multi/chair_assembly.py) · [修复与隔离](../../mdt_v10_multi/recovery.py)

## 来源和药学交接

- B/C 使用同一个未经投影的专科来源快照进行实际绑定。两组都将判断键放在模型可见的任务对象旁。R3 投影只影响 C 的阅读视图。规范时间线从原专科意见装配，采用原观察时点与日期精度。采纳路径和行动映射随 Chair 回执保存。[Chair 调用链](../../mdt_v10_multi/pipeline.py) · [R3 保留校验](../../mdt_v10_multi/projection.py)
- 新写的整体判断、行动、时序、处置理由和分歧以 `source_status=unresolved` 和空 P/E 数组进入科研稿。Evidence Auditor 同时收到完整患者来源、证据、专科原件及稿件条目。已核对来源通过定向修订进入规范对象，再以当前运行和修订稿指纹配对重审。仍有未核实的关联时，发布出口保留限制并保存科研稿。[审阅 Prompt](../../mdt_v10_multi/prompts/evidence_auditor.md) · [来源发布边界](../../mdt_v10_multi/safety.py)
- 报告级定向修订保留既有的目标定位、审核意见和 P/E 提交契约，由独立审阅发现驱动。首答 Schema 的字段删除涵盖该首答的结构修复。报告级修订是单独的角色阶段。[报告级修订契约](../../mdt_v10_multi/prompts/revise.md)
- 新药物或操作的增量目标可携带空患者来源。Pharmacy 必须在本次可见病历中独立找到相关 P，或保持未核对。熟悉的成分只要有新增临床前提也进入独立复核。药学判断依其目标和实际来源留档，Chair 原行动仍受独立来源审核。[增量核对实现](../../mdt_v10_multi/pharmacy.py) · [增量核对 Prompt](../../mdt_v10_multi/prompts/pharmacy_delta.md)

## 离线验收

四个相关测试模块共 78 项通过，覆盖请求 Schema、非法引用、同现多错、非目标字段保留、跨请求修复隔离、药学增量和 Readiness。[Chair 组装](../../mdt_v10_multi/tests/test_chair_assembly.py) · [定点修复](../../mdt_v10_multi/tests/test_chair_recovery.py) · [生产边界](../../mdt_v10_multi/tests/test_chair_production.py) · [语义验收](../../mdt_v10_multi/tests/test_semantic_validation.py)

另用脚本驱动的合成答复和禁网环境验证 5 条来源闭合路径。每次生成的初稿都有 11 项未绑定来源，覆盖整体判断、行动、时序、分歧和专科处置。五次运行的专科 Readiness 均通过，因此可以单独观测来源门槛的作用。

| 合成场景 | 选中的审阅 | 未绑定来源 | 决策段落 |
| --- | --- | ---: | --- |
| 11 项全部补齐，重审核对修订稿 | 重审 | 0 | 可呈现 |
| 初审返回空发现 | 初审 | 11 | 限制发布 |
| 修订漏掉一项，重审报告该发现已解决 | 重审 | 1 | 限制发布 |
| 空修订，重审报告原发现均已解决 | 重审 | 11 | 限制发布 |
| 修订完成，重审使用本次词表外的发现编号 | 初审 | 11 | 限制发布 |

完整补齐时保留初稿时间线、正式行动 ID 和时序链接。该合成数据没有外部证据，报告仍为 `restricted`。部分修订及空修订保留了所有未实际解决的初审发现。非法重审编号导致重审失败，发布出口选回原稿与对应初审。回放脚本为 `verify_source_closure.py`。摘要 `offline_source_closure.json` 的 SHA-256 为 `400763888e231d4cfb5030455a9fc56ca6ec51775180ca127dcf092a767424e2`。

**REQUIRES CLINICAL REVIEW** 以上为接口与发布边界的工程证据。真实模型的综合能力、行动协调、投影影响和重复性按各次调用验收记录判定。[B/C 实验设计](CHAIR_CONTROLLED_EXPERIMENT.md) · [输出验收矩阵](CHAIR_OUTPUT_ACCEPTANCE_MATRIX.md)
