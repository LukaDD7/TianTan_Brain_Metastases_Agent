## 独立对抗审查结论

基于 `6565f069` 后的当前工作树审查；未修改文件、未发起网络请求。

**固定 `scripts/v10_1_real_synthetic_e2e.py` 官方路径未发现 P0。** 其 StageBoyue 路径在每个物理 POST 前均有预留，32,768 输出未被削减，missing usage 保守计量，独审预算失败不会伪装成审核通过。

但通用 governed 契约仍有 **2 个 P1**，建议在宣称“所有 V10.1 真实流量均受 governed 保护”前修复。

### P1-1：任意注入 provider 可绕过物理 POST 台账和上限

- `mdt_v10_multi/pipeline.py:852-865` 只拒绝基础 `BoyueProvider` 和标记了 `test_only` 的错误配置；未拒绝其他自定义 provider。
- `mdt_v10_multi/pipeline.py:143-145` 将其直接接入 `StructuredLLM`，绕过 `StageBoyue.complete → transport.send → reserve_physical`。
- 直接构造 `Run` 也没有 `run_mdt` 中已有的基础 Boyue 检查。

**离线复现：** 注入未标记 `test_only` 的 provider，每次 `complete()` 调用两次被 mock 的低层 `http.request('POST', ...)`。配置 `max_physical_requests=15`，最终：
- mock POST 调用：**16**
- `result.model_requests`：**8**

即实际入口调用数超过硬上限，台账只记一半。固定 E2E 和 CLI 默认 `provider=None`，不经过此孔径。

**最小修复：** 抽出一个共享 provider 校验，在 `run_mdt` 和 `Run.__init__` 都执行：`provider='boyue'` 时只接受 `StageBoyue`；非 StageBoyue 替身必须显式 `provider='fake'` 且 `test_only=True`。增加“一个自定义 provider 多次 POST 必须在首次调用前拒绝”的回归。

### P1-2：已释放的 unsent 预留会被 `settle()` 复活并计费

- `mdt_v10_multi/transport.py:249-262` 在写前落盘失败或派发前超时时移除 attempt，并调用 `release_unsent()`。
- `mdt_v10_multi/budget.py:659-670` 正确将预留标为 `released`。
- 但 `mdt_v10_multi/budget.py:680-695` 的 `settle()` 不跳过 `released` 行，统一改为 `settled`；无 attempt 时还把首行当作响应行。
- 异常经 `mdt_v10/llm.py:217-218` 重抛后，`mdt_v10_multi/pipeline.py:367-370` 的 `finally` 会触发上述结算。

**离线复现：**
```text
release 后: (0, 0, 0), ['released']
settle 后:  (1, 100, 512), ['settled']
```

这是**多计未发送请求**，不是少计；会污染 physical POST 台账，并可能提前阻断后续真实运行。

**最小修复：** `settle()` 首先排除 `status == 'released'` 的行，已释放行不得再改变状态或写入 actual usage。增加经过真实 `Run.generate`、写前 `ReceiptWriteError` 和 dispatch-before-deadline 两条路径的回归，而非只测 ledger 方法。

## P2

### P2-1：必需下游没有纳入逻辑请求上限预留

`preflight()` 在 `mdt_v10_multi/budget.py:438-439` 检查逻辑请求数，但运行期 `_check_governed_capacity()`（`mdt_v10_multi/budget.py:384-398`）只检查物理请求和 tokens；`before_request()` 在 `mdt_v10_multi/budget.py:710-711` 只检查当前调用数。

离线反例：`max_model_requests=9`、一个恢复请求时 preflight 为 feasible，但 Prepare 第二次逻辑请求仍被允许，形成 **已调用 2 + 必需下游 8 > 上限 9**，最终独审会被挤出。

固定脚本上限 22，当前包络下不触发。

**最小修复：** 仅在新建逻辑预留时，额外检查 `len(calls) + 1 + len(self.reserve) <= max_model_requests`；物理 transport retry 不重复增加逻辑数。

### P2-2：governed 不执行工具和 HTTP 配额

`mdt_v10_multi/budget.py:837-847` 的 `max_tool_calls/max_http_calls` 硬门仅在 `self.config.bounded` 下运行；governed 只在 `mdt_v10_multi/budget.py:529-541` 告警。

离线反例：governed 下两项均设为 0，`tool(..., network=True)` 仍返回 `EXECUTED`，只产生 observation warning。

本次固定 E2E `external_tools=[]`，不影响 Boyue POST 硬上限，但配置语义并非全面 governed。

**最小修复：** 若这些字段在 governed 中应表示硬上限，则让 bounded/governed 共用硬门；否则新增独立配置名称，避免误导。

### P2-3：条件阶段未消耗文档所述共享恢复池

`mdt_v10_multi/budget.py:737` 仅以 `pending.attempt > 1` 判定 recovery，因此首次 `pharmacy_delta/revise/re_review` 均为 `recovery=False`。离线反例中 `max_recovery_requests=0` 仍允许首次 `revise`。

这与 `docs/v10.1/BUDGET_ARCHITECTURE.md:20,63` 的“条件修订共用恢复池”不一致；全局物理/token 上限仍有效。

**最小修复：** 明确设计后二选一：将 `CONDITIONAL_STAGES` 纳入 recovery 并同步调整 `can_reserve()`，避免双重预留；或修正文档和配置名称，明确该上限只覆盖结构恢复及 transport retry。

### P2-4：Campaign 仅是进程内上限

`CampaignBudget` 仅持有内存字典和锁（`mdt_v10_multi/budget.py:131-159`）；`scripts/v10_1_real_synthetic_e2e.py:34-50` 每次进程都新建实例。多个独立进程不能共享 run 数或 token/POST 占用。

单次脚本执行及同进程并发隔离没有问题；若授权跨进程有效，需要持久化分配记录和跨进程锁，或由一个进程统一调度整个 campaign。

## 已核实无问题的重点

1. **官方物理 POST 路径：** `StageBoyue.complete` 在 `mdt_v10_multi/budget.py:232-236` 进入 transport；每次 attempt 均在 `mdt_v10_multi/transport.py:235-267` 先预留、写前落盘，再调用唯一 POST。HTTPX 自身 retries 为 0。
2. **unknown/missing usage：** `mdt_v10_multi/budget.py:362-367,463-485` 保留输入估算和完整输出上限。额外离线验证“只有 prompt usage”得到：实际 input=80、output=None，上界 `(1,80,512)`，uncertain output=512，没有按 0 释放。
3. **重试身份：** 同一逻辑重试保持冻结 body/fingerprint，不同物理 attempt 使用独立 ID；重复 `settle()` 会报错。唯一发现的不一致是上述 released→settled。
4. **输出与必需下游：** governed 的 `output_limit()`（`mdt_v10_multi/budget.py:127-128`）保留配置的 32,768；固定脚本在 `scripts/v10_1_real_synthetic_e2e.py:27-33` 显式设置 32,768。物理/token 下游预留存在，未自动删除专科、主席或独审。
5. **并发与跨运行：** run 级 `RLock`、campaign 锁及 provider `for_run()` 拷贝隔离有效；现有并发测试通过。跨进程限制已单列。
6. **独审失败：** `audit_matches()`（`mdt_v10_multi/pipeline.py:669-682`）要求本运行、同稿件、完成状态及完成调用全部配对；失败时在 `mdt_v10_multi/pipeline.py:696-751` 进入 `review_status='unavailable'` 且不发布 decision。未发现“预算失败变成空 findings 审核通过”。

## 验证

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. \
/opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q -p no:cacheprovider \
  mdt_v10_multi/tests/test_budget_governor.py \
  mdt_v10_multi/tests/test_transport.py
```

结果：**61 passed in 5.37s**。另执行了上述纯离线反例。未运行真实 Boyue E2E。

**建议门槛：** 修复两个 P1 后再宣称通用 governed 闭环；若只运行当前固定脚本，继续保持默认 StageBoyue、单进程、`external_tools=[]`，未发现阻止该特定路径的 P0。