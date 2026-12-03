# 模型选择记录

## 冻结选择

真实模型 POST 前已冻结以下记录；实验期间未改变模型、Prompt、Schema、输入或评价标准。

| 项目 | 内容 |
|---|---|
| Flash model ID | `deepseek-v4.1-flash` |
| Comparator model ID | `deepseek-v4-pro` |
| Provider / endpoint | Boyue，`apicz.boyuerichdata.com`，同一已配置 endpoint |
| 选择依据 | `/models` 返回两个精确 ID；选择同系列 Pro 层级作为高能力候选，减少跨系列与跨 Provider 混杂；未把其他型号冒充为 `deepseek-v4.1-pro` |
| Function Calling | 机制由受控调用的真实 function call 验证；每次是否结构合格另计 |
| Structured Output | 使用双方完全相同的动态 Function Definition / JSON Schema；逐次合规结果见实验报告 |
| 上下文长度 | **UNKNOWN**，`/models` 未提供可信值；Runtime 的 131,072 是本地配置，不是 Provider 能力证明 |
| 最大输出 | **UNKNOWN**；双方请求 `max_tokens=32768`，不据此宣称 Provider 已验证支持该上限 |
| 参数兼容性 | 除 `model` 外请求 body 完全一致；`temperature=0`、`reasoning_effort=low`、`max_tokens=32768`，无 `seed`/`top_p` |
| 价格 | **UNKNOWN**，未获得可信价格，不估算或虚构成本 |

`deepseek-v4.1-pro` 不在 Boyue 当前 `/models` 返回中，故 **NOT RUN**。实际选择的 `deepseek-v4-pro` 是列表中的独立精确 ID；没有推断二者版本等价，也没有静默 fallback 到 Flash。

## 发现证据

- 初次发现：`workspace/traces/v10_1_chair_semantic_reliability_20261204/frozen_9cf6cd0/model_discovery/provider_models.json`，HTTP 200。
- live 入口在首次模型 POST 前再次执行 `/models` 核对冻结身份：`controlled_experiment/live_discovery/provider_models.json`。
- 因而本轮共发生两次模型发现 GET；它们不是模型 POST，不计入四个逻辑请求或四次物理 POST 上限。
- 冻结选择：`controlled_experiment/model_selection.json` 与 `live_model_selection.json`。

`/models` 仅提供 ID、`owned_by` 和 endpoint 类型等元数据，没有可信的模型基准、上下文/输出限制或计费信息。因此“Pro 更高能力”是用于选择 Comparator 的层级假设，不是预先证实的能力结论，也不能据此声称它是 Boyue 全列表中经基准证明的最高能力模型。选择它的主要实验价值是同 Provider、同系列、精确可用和参数可完全一致。

## 可比性与混杂

- 同一 Boyue 配置和精确请求模型 ID，响应中的 `model` 必须逐次与请求一致，否则停止后续实验。
- Provider 内部实际 checkpoint、路由、量化、系统包装和推理实现不可见，故仍存在 **UNKNOWN_INTERNAL_GATEWAY_ROUTING** 混杂。
- 未检查或新增其他 Provider，因为同一 Boyue endpoint 已存在满足实验目的的 Pro 候选；本实验不是跨 Provider 对照。
- 每个模型仅两次独立采样，只能评价该固定合成 Provisional Chair Diagnostic 的观察表现，不能推出统计显著或普遍能力排序。

## 调用后能力核验

四次真实响应均产生匹配的 Function Call 和可解析 JSON，证明这两个精确模型 ID 可通过当前 Boyue endpoint 使用本实验的函数调用机制。四次均未通过实际 Schema，故“Structured Output 支持”只能记为**接口可调用、任务合规未通过**，不能写成稳定支持。

本轮原始 discovery 的 `pro_available` 是旧常量 `deepseek-v4.1-pro` 的探测字段，因此为 false；这不表示实际 `deepseek-v4-pro` 缺席。独立审查后，后续脚本已增加独立 `comparator_model_id/comparator_available`，不改变历史回执。

临床正确性和是否适合真实病例均为 **REQUIRES CLINICAL REVIEW**；本记录不构成默认模型更换决定。
