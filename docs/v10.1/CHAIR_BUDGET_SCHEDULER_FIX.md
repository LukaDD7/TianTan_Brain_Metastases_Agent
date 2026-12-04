# Chair Campaign 预算与调度

本轮将真实 B/C 请求交给独立 Campaign 台账。每次发送前先持久化逻辑请求和最坏情况预留，再由现有生产 `Run.chair` 发起一次物理尝试。接收后按 Provider 实报逐项结算，未知部分继续占用剩余容量。Campaign 结束保留完整冻结计划和原始回执。

## 准入与结算

准入要求 `confirmed_usage + reserved_unknown_usage + active_reservations + new_worst_case_reservation <= 250000`，同时受单次输入、8,192 输出上限、八次物理尝试、冻结的 endpoint 和模型 ID 约束。输入预留为精确发送体的 UTF-8 字节数加 2,048，作为保守工程估计。每次读取实际结算后重新计算容量。

| Preflight 项 | 结果 |
| --- | ---: |
| 八槽合计最坏情况 | 318,040 tokens |
| Flash 四槽最坏情况 | 159,028 tokens |
| Comparator 四槽最坏情况 | 159,012 tokens |
| 全局硬上限 | 250,000 tokens |
| 建议余量 | 50,000 tokens |

全八槽的同时最坏情况超过上限。计划明确按滚动准入执行，Flash 的剩余最坏情况优先保护，容量足够时交错执行 Comparator。需要让出容量的 Comparator 槽位待第一遍后按原顺序检查。每个请求仅用已生效的台账容量入场。实际七份响应释放了多余预留，八槽得以执行，结束余量高于建议值。 [真实实验设计](CHAIR_CONTROLLED_EXPERIMENT.md)

| 结果类别 | 调度行为 |
| --- | --- |
| 本地 Preflight 或已观察的写前失败 | 记录零可能 POST，释放预留。物理尝试按观察计数 |
| 明确的 HTTP 400 | 保存原始及分类。型号不可用或配置不兼容仅停止该型号的待发槽位 |
| HTTP 401/403 | 停止 Campaign 并持久化认证归因 |
| HTTP 429、单次 5xx、Schema 拒收 | 保留该槽回执与结算，继续有容量的独立槽位 |
| 明确的 Provider 全局不可用 | 持久化全局停止；输出容量及未执行槽位 |
| 408、写后断连或响应丢失 | 已发或可能送达的逻辑请求只保留原次尝试，未知用量继续占用 |
| HTTP 200 但用量不完整 | 实报项正常结算。缺失项沿用各自预留 |
| 完整响应及用量 | 实报替换预留；重复结算和重新创建原预留被拒绝 |
| 冻结指纹或回执完整性失败 | 停止发送并保留已取得的原始产物 |

同一 Campaign 使用本地锁串行发送。中断恢复先核对计划指纹，再以持久化的原始错误、响应与结果结算活动预留。缺少可用证据的已保留槽位恢复为 `OUTCOME UNKNOWN`。结算后发现重复 completion ID 时，该槽 L1 与组件验收失败，由同一个结算结果派生运行目录的评分和全局结果。其他本来独立且有预算的槽位继续。 [Campaign 实现](../../scripts/v10_1_chair_real_validation.py) · [运输与回执](../../mdt_v10_multi/transport.py)

## 实际预算

| 字段 | 结算 |
| --- | ---: |
| confirmed_usage | 84,227 |
| reserved_unknown_usage | 40,796 |
| active_reservations | 0 |
| remaining_capacity | 124,977 |
| logical_requests | 8 |
| physical_attempts | 8 |
| physical_posts_upper_bound | 8 |

**VERIFIED** 8 个槽位结算，剩余可执行的预定槽位为 0，全局停止原因空。408 槽的输入预留为 32,604，输出预留为 8,192。该次实际用量和 Campaign 总费用均为 **UNKNOWN**。上一轮预算单独保存。

## 离线故障注入

测试覆盖缺用量后继续、Comparator 400 后 Flash 继续、紧预算下推迟再放行 Comparator、保守保留中断预留、一次性结算、同一槽位复活禁止、恰好触及硬上限、认证失败持久化、恢复 completion ID 后的重复回执和原始响应落盘。生产适配器故障注入同时覆盖 Schema 拒收、响应丢失与凭证回显隔离。后续审查补丁的故障路径为 **IMPLEMENTED BUT NOT FULLY VERIFIED**，已有离线回归证据。 [Scheduler 测试](../../mdt_v10_multi/tests/test_chair_real_validation.py) · [独立审查](INDEPENDENT_REVIEW.md)
