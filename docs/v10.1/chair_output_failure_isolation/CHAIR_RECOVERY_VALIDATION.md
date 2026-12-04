# Chair 单次字段修复验证

## 冻结首答

**VERIFIED** 使用原实验的 `flash-c1`。历史发送体、原始 HTTP 响应字节、工具参数、合成上下文及原始候选均经指纹或逐值比对。原始首答包含完整的备选说明 `actions[0].alternatives[0]`，同时将整体判断、行动、理由及放疗处置理由退化为单字。冻结提交 `7a12549` 的生产 `SemanticChairRecovery` 拒绝首答，并开放四个退化字段以及仅允许追加一条药学处置的范围。历史执行台账在当时的代码下开放四个标量字段。本次修复使用冻结提交的五项范围。

**VERIFIED** 修复请求由生产 `SemanticChairRecovery` 的 `FieldCorrections` 生成。原系统提示和原始用户输入使用历史原文，待修候选与编辑范围追加至末尾。探针使用生产 Boyue 适配器强制调用该修复函数。预检最多一条新逻辑请求及一次物理尝试，输出上限 8,192，字节估计加 2,048 的输入预留为 29,925，合计预留 38,117 tokens。历史首答按离线回放处理，修复 POST 单独结算。 [探针](../../../scripts/v10_1_chair_output_recovery_probe.py)

## 禁网对照

**VERIFIED** 用构造的补丁经本地假 HTTP 回执进入生产适配器及合并器。允许范围内的五项修改通过合并，原备选说明及行动键保留。首答的依赖图没有边，补丁合并仍为同一张图。范围测试另覆盖一条已有依赖和原处置条目，同时追加缺失处置并定点改原处置理由，能识别对依赖及判断键的越界改写。运行探针测试和既有生产恢复测试共通过 23 项。 [范围测试](../../../mdt_v10_multi/tests/test_chair_output_recovery_probe.py) · [生产恢复测试](../../../mdt_v10_multi/tests/test_chair_recovery.py)

**VERIFIED** 禁网对照通过候选语义校验后，在规范稿校验中暴露了独立阻断。继承的放疗病历观察 `S049` 对应 `P0005`，有效观察后附有数十条收束语及重复短句。现有内容检查拒绝运行时装配后的 `timeline/7/statement`。冻结版本尝试把该问题映射为 Chair 修复范围时抛出 `canonical repair target outside semantic Chair contract`。原件需要留存，修复范围无权编辑上游观察。此对照的正式报告为 `incomplete`，无发布决策。 [Chair 装配](../../../mdt_v10_multi/chair_assembly.py) · [生产恢复](../../../mdt_v10_multi/recovery.py)

## 真实 Provider 修复

| 阶段 | 结果 | 校验与保留结果 |
| --- | --- | --- |
| 历史首答离线回放 | 0/1 接纳 | 四条单字叙述，一项缺失专科处置 |
| 一次字段级修复 | HTTP 200，`tool_calls`，工具 JSON 合法 | 五项均在允许范围内。四项标量返回原有的“调”“缺”“待”“待”，实际写入仅有新增药学处置，其理由为“云”。 |
| 合并候选接纳 | 0/1 接纳 | 五条单字叙述仍被拒绝。完整备选说明、原处置判断键和空边依赖图均保留，越界改动为 0。首答与补丁都停在语义校验，未触及禁网对照发现的上游阻断。 |
| 发布 | `incomplete` | Readiness Gate 保留限制，未发布决策。 |

**VERIFIED** 实际一次逻辑修复对应一次物理 POST，耗时 72.25 秒。Provider 实报输入 7,230、输出 1,064、总计 8,294 tokens，输出明细为 reasoning 905、text 158。网关请求 ID 为 `a6ea456e-d0c3-9c38-9b54-ed98c90a1506`，completion ID 为 `chatcmpl-a6ea456e-d0c3-9c38-9b54-ed98c90a1506`。

原始请求、响应、用量和校验配对位于本地 `workspace/traces/v10_1_chair_output_ablation_teNZfF/recovery/`，请求 SHA-256 为 `5eedc0ca1c99dc9dd5b56b3b1d92ad9dd5189b0e0f33684fb843a8b7782e3fa7`，响应 SHA-256 为 `fbede367d7eec883a9186da0ff84a07c20a1c07f79337582a97001e0d783934a`。

**UNKNOWN** 一次恢复无法估计生产恢复成功率，也无法区分通用函数生成问题与候选原文对定点修复的影响。**REQUIRES CLINICAL REVIEW** 新增处置含单字理由，在工程校验阶段拒绝，临床正确性未获评估。
