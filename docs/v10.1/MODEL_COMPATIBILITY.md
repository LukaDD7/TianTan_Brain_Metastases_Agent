# Boyue 模型能力与兼容性核查

## 实际发现

本轮通过当前 Boyue endpoint 的 `/models` 做了一次真实 GET，HTTP 200。精确模型 ID 结果：

| 请求目标 | discovery 结果 | 本轮模型 POST |
|---|---|---:|
| `deepseek-v4.1-flash` | 列出；可用 | 3 |
| `deepseek-v4.1-pro` | **未列出** | 0 |

列表中存在 `deepseek-v4-pro` 和 `deepseek-v4-pro-0813`，但它们不是请求的精确 `deepseek-v4.1-pro`。本轮没有用它们或其他模型替换 Pro，没有 Provider fallback。

三次 Flash 调用均实际接受 `max_tokens=32768`、`temperature=0`、`reasoning_effort=low`、`stream=false` 和强制 Function Calling，返回匹配的自报 model、completion ID、Provider request ID、usage 和 `finish_reason=tool_calls`。这是 **VERIFIED（这三次 Boyue 回执）**，不是对网关后端实现或未来服务行为的独立证明。

## 未知项

- `/models` 未提供可核验的上下文窗口、最大输出天花板、seed 支持或可靠价格。本轮请求未发送 seed/top_p；相同生成参数以冻结请求体为准。
- 精确 Pro ID 的 Function Calling、Structured Output、上下文、输出、reasoning 和费用均为 **UNKNOWN / NOT_RUN**。
- 货币成本为 **UNKNOWN**，没有根据名称或第三方价格虚构估算。
- “本次未列出”不证明 Pro 永久不可用；若下一轮重试，必须先重新 discovery，仍禁止静默替换型号。

原始发现回执：`workspace/traces/v10_1_chair_interface_model_matrix_20261203/provider_models.json`。讨论包包含其合成、去凭证副本。
