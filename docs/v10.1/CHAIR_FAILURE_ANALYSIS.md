# Chair 四次真实调用失败分析矩阵

## 1. 原始证据与方法

分析对象为 `controlled_experiment/invocations/` 下四次真实调用的 `provider_outputs.json`。每次均直接读取 Provider 原始 function arguments，离线解析 JSON，并用该次 `provider_requests.json` 中实际发送的 Function Schema 重算校验。没有使用汇总表替代原始输出，也没有修改历史回执。

| 调用 | 模型 | invocation |
|---|---|---|
| B1 | `deepseek-v4.1-flash` | `20261203T201954_8364f6b53a1e` |
| D1 | `deepseek-v4-pro` | `20261203T202039_29019e6fffcb` |
| D2 | `deepseek-v4-pro` | `20261203T202339_0166d5cfda1a` |
| B2 | `deepseek-v4.1-flash` | `20261203T202916_1b4b39de347b` |

共同结果：函数名正确、arguments 为可解析 JSON object、`finish_reason=tool_calls`，但原始 arguments 全部未通过实际 Schema，Runtime 均未接纳。故 finish reason 不能解释为 Schema 成功，也不能在缺乏证据时解释为输出截断。

## 2. 原始输出量化

| 指标 | B1 | D1 | D2 | B2 |
|---|---:|---:|---:|---:|
| 原始 arguments 字符数 | 8,850 | 9,049 | 56,021 | 6,482 |
| reasoning 字符数 | 19,819 | 31,748 | 25,030 | 17,925 |
| 离线 Schema 错误数 | 53 | 5 | 13 | 38 |
| sequence 错误 | 8 | 2 | 8 | 12 |
| differences 错误 | 6 | 0 | 2 | 2 |
| dispositions 错误 | 39 | 3 | 3 | 24 |
| 明显 action 正文 | 7 个完整 | 6 个单字退化 | 4 个单字退化 | 5 个完整 |
| 其他显著现象 | 尾部仅剩引用 | 行动和理由单字化 | 22 个 current_status；某 risks 3,358 项；重复循环 | 尾部仅剩引用 |

合计描述性 usage：Flash 两次 input 20,766、output 20,537、reasoning 12,585、耗时 82.471 秒；Pro 两次 input 20,734、output 40,198、reasoning 14,200、耗时 516.564 秒。成本 UNKNOWN。样本仅够描述本实验，不足以形成稳定模型排名。

## 3. 逐调用调用链与失败字段

### B1 — Flash

**VERIFIED 原始输出：** 7 个 action 的 action/rationale 正文完整，decision gaps 和 uncertainties 也有实际内容；4 个 sequence 仅留 P/E 引用，3 个 differences 仅留 P，13 个 dispositions 仅留 P。

**Schema 重算：** 53 个错误：sequence 8、differences 6、dispositions 39。缺失的是 required statement、roles、target、disposition、action_refs 等，不是引用格式小误差。

**Reasoning 对照：** reasoning 中明确规划了完整 sequence statement/action_refs 以及 disposition target/disposition/statement，但最终 arguments 没有生成这些字段。

**归因：**

- JSON parse：通过，不是原因。
- Pydantic/Runtime 裁剪：不可能解释，因为原始 wire arguments 已缺字段。
- 接口：**INFERRED 强相关**。错误集中在高结构密度、跨字段引用的尾部对象。
- 模型/Provider 工具生成：**VERIFIED 原始 arguments 未完成任务**；二者内部贡献 UNKNOWN。
- 临床综合完全失败：**不成立**，行动正文完整。

### D1 — Pro

**VERIFIED 原始输出：** 6 个 action 全退化为单字，例如 action 为“由/调/获/安”，rationale 为“两/缺/当”；1 个 sequence 仅 P，1 个 disposition 仅 P。

**Schema 重算：** 5 个错误：sequence 2、dispositions 3。单字 action/rationale 本身满足非空字符串 Schema，因此 Schema 错误数低不代表内容可用。

**Reasoning 对照：** reasoning 中规划了完整行动，但最终 arguments 的行动正文不是完整规划内容。

**归因：**

- 接口缺字段：存在于 sequence/disposition。
- 独立正文退化：**VERIFIED**，不能由删除 P/E 字段推定会消失。
- Runtime 内容充分性：应拒绝单字，但拒绝不是单字的来源。
- Provider/模型内部原因：UNKNOWN。

### D2 — Pro

**VERIFIED 原始输出：** 4 个 action 单字；22 个 current_status；4 个 sequence 仅 P；1 个 difference 仅 E；1 个 disposition 仅 P；某 action 的 `risks` 有 3,358 项并伴严重重复。

**Schema 重算：** 13 个错误：sequence 8、differences 2、dispositions 3。单字行动和超长 risks 可在字符串/数组层面结构合法，却在内容与工程任务层面失败。

**归因：**

- 引用/跨字段失败与正文退化同时存在。
- 重复循环有直接原始证据，不依赖历史 rubric 的 `conditional` n-gram flag。
- 输出更多不等于信息更多；Token efficiency 明显差，但不作普遍 Pro 能力结论。

### B2 — Flash

**VERIFIED 原始输出：** 5 个 action 正文完整；6 个 sequence 仅 P/E；1 个 difference 仅 P；8 个 dispositions 仅 P。

**Schema 重算：** 38 个错误：sequence 12、differences 2、dispositions 24。

**Reasoning 对照：** 与 B1 相同，reasoning 规划了完整字段，最终 arguments 留下引用而丢失主要语义字段。

**归因：** 与 B1 一致的接口/结构化生成失效模式；同时说明 Flash 不是“不会生成行动正文”。

## 4. 失败机制矩阵

| 失败字段/现象 | B1 | D1 | D2 | B2 | 接口责任 | Runtime 责任 | 模型/Provider 原始生成责任 | 新接口能否预期解决 |
|---|---|---|---|---|---|---|---|---|
| action/rationale 单字 | 否 | 是 | 是 | 否 | 内容充分性边界原不足；不是 action 字段要求过长的必然结果 | 应检测并隔离，不能修复为程序自创正文 | **VERIFIED** | UNKNOWN；需独立正文退化测试 |
| sequence 缺 statement/action_refs | 是 | 是 | 是 | 是 | **强相关：重复 statement/P/E + action graph 耦合** | 必须拒绝不完整依赖对象 | **VERIFIED** | 可消除冗余要求，但 action refs 仍需模型生成 |
| differences 缺 statement/roles | 是 | 否 | 是 | 是 | 分歧对象要求重复来源与正文 | 不得自动制造分歧 | **VERIFIED** | 减少字段可降低耦合，是否生成为 UNKNOWN |
| dispositions 缺 statement/target/disposition | 是 | 是 | 是 | 是 | **强相关：逐专科台账 + S/P/E 绑定耦合** | 覆盖校验必要，但不能补写立场 | **VERIFIED** | target 继承来源可减少负担；实际处置仍必要 |
| risks 大规模重复 | 否 | 否 | 是 | 否 | 缺少工程循环防护 | 应隔离该 action，保留其他候选 | **VERIFIED** | 不能只靠 Schema 精简解决 |
| 长 current_status 重复 | 未作为主要异常 | 否 | 是 | 否 | 状态重建职责过宽 | 可去重/检测，但不应自动决定临床状态 | **VERIFIED** | S adoption 和去重输入可能降低机会，效果 NOT RUN |
| reasoning 有规划但 arguments 缺字段 | 是 | 是 | 是 | 是 | Schema/工具输出通道需单独验收 | Recovery 无法恢复不可见语义 | **VERIFIED** | 新工具契约需真实 Provider 验证 |
| Runtime 将完整字段变成引用 | 否 | 否 | 否 | 否 | 无 | **排除为本次原因** | 不适用 | 不适用 |
| `finish_reason=tool_calls` 表示成功 | 否 | 否 | 否 | 否 | 成功标准必须另算 | Runtime 正确 fail-closed | 不适用 | 评价指标需固定 |

## 5. 评价器与统计限制

- **VERIFIED：** 历史 rubric 将合法枚举 `conditional` 的重复计为正文循环，B1/B2 repetition flag 存在假阳性，不应纳入模型循环结论。
- **VERIFIED：** D2 有独立、直接的 3,358 项 risks 和大规模重复证据。
- **UNKNOWN：** B1/B2 的字段缺失究竟由模型解码、网关工具调用序列化还是 constrained decoding 策略造成，本地响应无法进一步拆分。
- **样本限制：** 同一合成病例、同一新接口、每模型两次。0/4 能否定“该接口已证明稳定”，不能证明“所有模型都不行”，也不能作统计显著性声明。
- **历史 A1/A2：** 属旧接口，不与本四次混合计算成功率。

## 6. 对重构的直接约束

1. 把 B1/B2 用作“减少跨字段引用和尾部台账”的反例，不要把它们描述为所有正文为空。
2. 把 D1/D2 用作“内容充分性和重复防护必须独立存在”的反例，不要声称删 P/E 就能修复。
3. 评价顺序固定为 Provider success → function JSON → actual Schema → Runtime binding → content adequacy → specialist integration → provenance/temporal consistency → publication safety。
4. 每一层独立计量；前一层成功不自动给后一层加分。
5. 定点修复只能要求模型补缺失临床字段，不能让 Runtime 根据 reasoning 或相似文本补写 arguments。
6. 原始 Provider 响应必须完整保留，即使候选被拒；修复失败不得静默接受退化原文。

## 7. 原始回执精确复核补充（2026-12-04）

本节不改变上述历史结论，只补充可直接重算的原始证据。本次复核分支为 `v10.1-chair-cognitive-redesign`，基线 `ccb339a60c3ba6fb37f36ca7d12b2a15f2d76b57`；未联网、未运行 Provider、未修改任何回执。

### 7.1 实际文件位置与校验权威

实验根目录以下记为 `<EXP>`：

`workspace/traces/v10_1_chair_semantic_reliability_20261204/frozen_9cf6cd0/controlled_experiment/`

每次调用的实际文件布局是：

- 请求：`<EXP>/invocations/<invocation>/roles/orchestrator/provider_requests.json`；
- 原始响应：`<EXP>/invocations/<invocation>/provider_outputs.json`，不在 `roles/orchestrator/` 内；
- 冻结 Schema：`<EXP>/revised_schema.json`。本轮未发现任务描述所示的 `revised_context/schema/` 子目录，实际输入文件为 `revised_context.json` 与 `revised_schema.json`。

四个请求文件和四个响应文件均为含一条记录的 JSON array。逐次取请求的 `body.tools[0].function.parameters` 作为实际发送 Schema，取响应的 `wire_arguments` 解析后直接校验；四次请求内 Schema 均与 `revised_schema.json` 完全相等，因此没有用另一个本地模型 Schema 替代历史请求 Schema。校验器为 Python `jsonschema 4.19.2`，由 `validators.validator_for(schema)` 选择。

### 7.2 Function 外层、strict 与 Schema 是三个独立结果

| 调用 | 请求 body 递归搜索 `strict` key | function 名匹配 | arguments JSON object | finish reason | 实际 Schema 错误 |
|---|---|---:|---:|---|---:|
| B1 | 无 | 是 | 是 | `tool_calls` | 53 |
| D1 | 无 | 是 | 是 | `tool_calls` | 5 |
| D2 | 无 | 是 | 是 | `tool_calls` | 13 |
| B2 | 无 | 是 | 是 | `tool_calls` | 38 |

四次的 `body.tools[0].function` 均只有 `name`、`description`、`parameters`，没有显式 `strict: true`，也没有 `strict: false`；递归搜索整个请求 body 同样没有 `strict` key。因此准确结论是“**四次请求均未显式传递 strict 参数**”，不能进一步断言 Provider 服务端没有任何内部约束，也不能据此认定补加 strict 就会修复正文退化或重复。

所有 Schema 错误均为 required 属性缺失，精确路径如下：

| 调用 | `sequence` | `specialist_differences` | `specialist_dispositions` |
|---|---|---|---|
| B1 | `[0..3]` 各缺 `statement/action_refs`，共 8 | `[0..2]` 各缺 `statement/roles`，共 6 | `[0..12]` 各缺 `statement/target/disposition`，共 39 |
| D1 | `[0]` 缺 `statement/action_refs`，共 2 | 0 | `[0]` 缺 `statement/target/disposition`，共 3 |
| D2 | `[0..3]` 各缺 `statement/action_refs`，共 8 | `[0]` 缺 `statement/roles`，共 2 | `[0]` 缺 `statement/target/disposition`，共 3 |
| B2 | `[0..5]` 各缺 `statement/action_refs`，共 12 | `[0]` 缺 `statement/roles`，共 2 | `[0..7]` 各缺 `statement/target/disposition`，共 24 |

所以四次均可记为 function-call 外层完成，但 Schema 通过为 **0/4**；不能把 `finish_reason=tool_calls` 或函数名匹配记作任务成功。

### 7.3 D1/D2 单字与重复的精确原始值

单字判定使用解析后的字符串长度恰好为 1，不是人工概括：

| 调用 | 原始路径 | 按数组顺序的值 | 单字字段数 |
|---|---|---|---:|
| D1 | `actions[0..5].action` | `由、调、获、由、安、在` | 6/6 |
| D1 | `actions[0..5].rationale` | `两、缺、当、间、当、当` | 6/6 |
| D2 | `actions[0..3].action` | `调、药、正、重` | 4/4 |
| D2 | `actions[0..3].rationale` | `左、云、患、左` | 4/4 |

D1 两处引用数组按精确字符串去重，结果和全部频次如下：

| 原始路径 | 总项数 | unique | 精确频次 |
|---|---:|---:|---|
| `sequence[0].p_refs` | 297 | 7 | `P0008=291`；`P0002/P0003/P0004/P0005/P0006/P0007` 各 1 |
| `specialist_dispositions[0].p_refs` | 264 | 7 | `P0005=247`、`P0004=5`、`P0008=3`、`P0006=3`、`P0002=2`、`P0007=2`、`P0003=2` |

D2 的 `actions[3].risks` 共 **3,358** 项，精确字符串仅 **15** 种。除 `活=1` 外，其余 **14 种全部是冻结 Schema 的 `$defs.MDTAction.properties` 字段名**：

| 值 | 次数 | 值 | 次数 |
|---|---:|---|---:|
| `risks` | 422 | `rationale` | 421 |
| `prerequisites` | 212 | `pharmacy_conditions` | 211 |
| `p_refs` | 211 | `priority` | 210 |
| `intent` | 210 | `kind` | 210 |
| `action_key` | 209 | `parameters` | 209 |
| `alternatives` | 208 | `action` | 208 |
| `components` | 208 | `procedure` | 208 |
| `活` | 1 |  |  |

`MDTAction` 共 16 个属性；没有出现在该 risks 唯一值集合中的两个属性是 `e_refs` 和 `pharmacy_change`。字段名进入 risks 是原始输出的直接词法证据，但仍不能单凭这一事实区分模型解码、Provider 工具层序列化或 constrained decoding 的内部贡献。

### 7.4 为什么低 Schema 错误数仍不是“接近成功”

冻结 Schema 对 `MDTAction.action` 和 `rationale` 只要求 `type=string`、`minLength=1`、`pattern=\S`；单字均合法。`MDTAction.risks` 只要求字符串数组，未设 `uniqueItems` 或 `maxItems`；上述 `p_refs` 数组也未设唯一性或上限。因此：

- D1 的 12 个单字字段、两处数百项重复引用均不增加 Schema 错误数；
- D2 的 8 个单字字段和 3,358 项 risks 也不增加 Schema 错误数；
- D1 的 5 个 Schema 错误只说明 required 缺失较少，绝不代表语义完成度高；
- Schema、内容充分性、重复防护和临床安全必须分别验收，不能以一个总分或 function 成功代替。

字符数均按 Python `len(wire_arguments)` 的 Unicode 字符计数，不是 UTF-8 字节数或 Provider token 数。unique 和频次均按解析后数组元素的精确字符串相等计算，不作语义去重。

### 7.5 可复现离线方法

在仓库根目录执行以下只读命令即可重建本节的核心计数；它不写入文件、不访问网络：

```bash
python3 - <<'PY'
import json
from collections import Counter
from pathlib import Path
from jsonschema import validators

root = Path("workspace/traces/v10_1_chair_semantic_reliability_20261204/frozen_9cf6cd0/controlled_experiment")
calls = [
    ("B1", "20261203T201954_8364f6b53a1e"),
    ("D1", "20261203T202039_29019e6fffcb"),
    ("D2", "20261203T202339_0166d5cfda1a"),
    ("B2", "20261203T202916_1b4b39de347b"),
]
frozen = json.loads((root / "revised_schema.json").read_text())

def has_strict(value):
    if isinstance(value, dict):
        return "strict" in value or any(has_strict(v) for v in value.values())
    if isinstance(value, list):
        return any(has_strict(v) for v in value)
    return False

for label, invocation in calls:
    directory = root / "invocations" / invocation
    request = json.loads((directory / "roles/orchestrator/provider_requests.json").read_text())[0]
    output = json.loads((directory / "provider_outputs.json").read_text())[0]
    body = request["body"]
    schema = body["tools"][0]["function"]["parameters"]
    arguments = json.loads(output["wire_arguments"])
    validator = validators.validator_for(schema)(schema)
    errors = sorted(validator.iter_errors(arguments), key=lambda e: list(e.absolute_path))
    groups = Counter(e.absolute_path[0] for e in errors)
    print(label, "strict=", has_strict(body), "schema_eq=", schema == frozen,
          "chars=", len(output["wire_arguments"]), "errors=", len(errors),
          "groups=", dict(groups), "finish=", output["finish_reason"],
          "function_match=", output["expected_function"] == output["returned_function"])
    for error in errors:
        print("ERROR", list(error.absolute_path), error.message)
    if label in {"D1", "D2"}:
        print("action=", [a["action"] for a in arguments["actions"]])
        print("rationale=", [a["rationale"] for a in arguments["actions"]])
    if label == "D1":
        print("sequence[0].p_refs=", Counter(arguments["sequence"][0]["p_refs"]))
        print("dispositions[0].p_refs=",
              Counter(arguments["specialist_dispositions"][0]["p_refs"]))
    if label == "D2":
        risks = arguments["actions"][3]["risks"]
        counts = Counter(risks)
        print("risks total/unique=", len(risks), len(counts), "counts=", counts)
        print("schema field names=", sorted(set(counts) & set(schema["$defs"]["MDTAction"]["properties"])))
PY
```

该 replay 只验证历史响应的结构和描述性内容，不产生新的 Provider 样本，不验证 Runtime 后续 binding、临床正确性或新接口效果。
