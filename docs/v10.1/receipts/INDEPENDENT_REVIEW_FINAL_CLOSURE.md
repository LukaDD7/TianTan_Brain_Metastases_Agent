# 独立 Reviewer 最终定点复核原文

结论：**三个原反例均已关闭；本轮未发现新的 token 双计、少计或 Campaign 越过。实际在线生产能力仍为 NOT VERIFIED。**

- **验收 cap：VERIFIED（配置级）**
  - `acceptance_config()` 与 `main()` 确实使用同一配置来源：`scripts/v10_1_real_synthetic_e2e.py:20-30,44-45`。
  - 纯内存 preflight：首跑需 input 1,172,736 / output 491,520，第二跑需 1,412,736 / 655,360，二者均 `feasible=true`。
  - 测试直接导入同一个 `acceptance_config()`，不是复制配置：`mdt_v10_multi/tests/test_budget_governor.py:298-307`。但没有调用 `main()` 做端到端验收。

- **空白 episode：VERIFIED**
  - 现在对 treatment line、stop reason 和全部日期文本执行 `strip()`，同时保留有效 components/responses：`mdt_v10_multi/models.py:186-191`。
  - 内存探针确认 reference-only、空白行、纯空白日期均拒绝；合法治疗线及“空字符串＋有效日期”仍接纳。
  - 对应回归覆盖见 `mdt_v10_multi/tests/test_semantic_contract.py:98-111`。

- **cap=1024 条件修订：VERIFIED**
  - mandatory 与 conditional 已拆分，条件阶段从 recovery 扣除后只计入一次总需求：`mdt_v10_multi/budget.py:391-414`；`can_reserve()` 复用该检查：`mdt_v10_multi/budget.py:601-612`。
  - 时间预留同步排除条件阶段：`mdt_v10_multi/budget.py:591-594`。
  - 内存探针在 cap=1024 和 1536 下均完成 `revise → re_review` 两次派发与结算；测试也实际执行两阶段，而非只检查预检：`mdt_v10_multi/tests/test_budget_governor.py:286-295`。

- **Campaign：未越界，但第二跑有条件**
  - 第二跑先按首跑实报上界缩减 Campaign，再由 `CampaignBudget.register()` 拒绝超额配置：`scripts/v10_1_real_synthetic_e2e.py:49-60`、`mdt_v10_multi/budget.py:146-163`。
  - 用既有首跑回执验证：首跑 input 上界 79,065，剩余 1,420,935；新第二跑申请 1,420,000，**可被接纳，余量 935**，见 `workspace/traces/v10_1_real_synthetic_e2e/20261203T100446_ff6c529237b5/execution.json:1615-1618`。
  - 若未来首跑 input 超过 80,000，第二跑会失败关闭，而不是越界；这种首跑后的第二跑可用性不作保证。

本轮未联网、未修改文件、未启动工作流；所述 158 项测试未独立复跑，仅进行了只读检查和上述纯内存探针。

## 主 Agent 最终核实

主 Agent 另行运行最终 V10.0/V10.1 全量回归，结果为 **410 passed in 138.12s**，回执为 `full_regression_20261203.txt`。最后配置测试还按第一次实际 estimated upper bound 建立第二次剩余 Campaign，确认 1,420,000 输入申请在 1,420,935 余量内；这不是第三次运行。所有结论仅限当前工作树的离线/配置级验证，真实 Boyue 最新组合仍为 **NOT RUN**。
