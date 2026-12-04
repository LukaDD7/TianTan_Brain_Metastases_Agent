# Boyue Strict Function Calling 能力核验报告

## 结论

**VERIFIED：** Boyue 配置端点接受了普通 Function Calling 与显式 `function.strict=true` 的两次合成非临床请求，均返回 HTTP 200、正确函数、合法 JSON、精确 sentinel 和 Provider usage。两次请求各只有一个物理 POST，无重试。

**ACCEPTED BUT ENFORCEMENT UNVERIFIED：** 普通模式也精确遵守同一 Schema，未形成“plain 错、strict 对”的差分，也没有 Provider 文档或响应元数据证明服务端执行了约束解码。因此只能证明参数被接受，**不能证明 Strict enforcement 生效**。

**NOT RUN：** Chair D 条件未执行。实验脚本只接受绑定到冻结 probe plan/results/raw response 的 `enforcement_verified=true`；本次 verdict 为 false，未使用调用方布尔值绕过。

## 实验契约

- 冻结代码：`2e83b680f9c53ac61f84250c1f9bbdc1ccca6ccf`。
- Provider：同一 Boyue 配置端点；模型：`deepseek-v4.1-flash`。
- 输入：`SYNTHETIC_TEST_ONLY` 非临床 sentinel 探针，不含患者资料。
- 参数：`temperature=0`、`reasoning_effort=low`、`max_tokens=32768`、`stream=false`。
- plain 与 strict 的请求递归比较仅有 `tools/0/function/strict` 差异。
- 成功评价在调用前冻结；HTTP 200 或参数被接受均不单独等于 enforcement。

## 原始结果

| 模式 | POST | HTTP | Function / JSON / Schema / Runtime | Sentinel | Input | Output | 总 usage |
|---|---:|---:|---|---|---:|---:|---:|
| plain | 1 | 200 | 全部通过 | 精确匹配 | 432 | 143 | 575 |
| strict | 1 | 200 | 全部通过 | 精确匹配 | 432 | 147 | 579 |
| 合计 | 2 | — | — | — | 864 | 290 | 1,154 |

response ID 均存在且不同；未观察到缺失 usage、预算越界、重试或修复。费用 **UNKNOWN**，Provider 内部实现 **UNKNOWN**。

原始材料：

- `workspace/traces/v10_1_chair_cognitive_redesign/real_provider_2e83b68/strict_probe/results.json`
- 同目录 `enforcement_verdict.json`、`probe_plan.json`、`probe_rubric.json`
- 同目录 `plain/`、`strict/` 的冻结请求与 Schema
- 同目录 `invocations/<run_id>/` 的原始 envelope、function arguments、usage、预算与传输记录

verdict 绑定 source commit、plan/results/freeze manifest SHA-256 和两个 request body SHA-256，防止用过期探针授权 D。

## 能力边界

本次结果区分三件事：

1. **JSON / Function Calling：VERIFIED**，仅限该探针。
2. **strict 参数被接受：VERIFIED**，仅限该端点、模型与请求。
3. **Strict Schema-constrained decoding：UNKNOWN**，未观察到可区分 enforcement 的证据。

不能把本报告写成“Boyue 已验证支持 Strict”，也不能把 plain 的成功当作 strict 无效；两种结论都超出现有证据。
