# Safety Invariant 校验作用域设计

> 适用范围: `core/safety_invariants.py` 剂量类规则 (SI-002 / SI-003 / SI-008) 与 `core/guardrail_runner.py` streaming checks
> 版本: v8.5.1 WP-F (方案 2 已落地) + WP-G (方案 1 规划中)
> 维护者: TiantanBM Agent Core
> 上一次更新: 2026-05-08

---

## 1. 背景: 我们为什么反复踩同一个坑

`run_safety_check` 与 `run_streaming` 均使用纯正则在**扁平化报告/SA 输出文本**上提取剂量数字, 然后与上限阈值比对。这种实现方式有一个根本盲点:

> **正则不知道这条剂量字面是"历史给过的"还是"我们现在推荐的"。**

最近一次 case 638114 的提交失败完整复现了这个问题:

```
报告 Module 1: 既往治疗史
  2013-12 伽马刀 中心36Gy/周边18Gy   ← 历史
  2018-02 伽马刀 中心32Gy/周边16Gy   ← 历史

报告 Module 4: 治疗推荐
  推荐 fSRT 27Gy/3f                  ← 当前 (合规)

校验结果:
  SI-002 SRS_dose_ceiling: SRS 单次剂量 36Gy > 24Gy   ❌ SUBMISSION BLOCKED
```

历史项目中也有过类似事件:
- TAS-102 / 贝伐 等历史方案触发 SI-001 KRAS+anti-EGFR 误报
- 既往 WBRT 50Gy 触发 SI-003 WBRT 上限误报

根因相同: **校验器与生成器共享同一个非结构化通道**, 校验作用域无界, 看到了不属于自己的文本。

---

## 2. 修复路线: 两阶段方案

| 阶段 | 名称 | 实现方式 | 状态 | 误报降幅 |
|---|---|---|---|---|
| 方案 2 (短期) | Section-scoped scanning | markdown header 切段, 历史段不扫 | ✅ v8.5.1 已上线 | ~80% |
| 方案 1 (中期) | 结构化产物校验 | guardrail 优先消费 typed JSON 字段 | 🟢 v8.6.0 WP-G1+G3 已上线 | 100% (typed 路径) |
| 方案 1 后续 | SA prompt 强制填字段 | 放疗/内科 SA 必须填 recommended_regimens | 🟡 v8.6.x WP-G2 待办 | — |

两个方案**叠加而非互斥**: 方案 1 上线后, 方案 2 仍作为 markdown 自由文本上的最后一道兜底。

---

## 3. 方案 2 — Section-Scoped Scanning (已落地)

### 3.1 机制
在剂量类 check 函数运行 regex **之前**, 调用 `filter_recommendation_sections(report_text)`:

1. 按 markdown H1-H6 切段
2. 标题命中 `_HISTORICAL_SECTION_PATTERNS` (`既往治疗史`/`治疗时间线`/`Past Treatment`/`Module 1` 等) → 进入 skip 模式
3. 跟踪 header depth: 子标题不会过早退出 skip
4. 仅返回非历史段的拼接文本

### 3.2 仅作用于剂量类规则
| 规则 | 是否套 filter | 原因 |
|---|---|---|
| SI-002 SRS dose | ✅ | 历史 SRS 剂量与当前 SRS 推荐字面无差异 |
| SI-003 WBRT dose | ✅ | 同上 |
| SI-008 Dexamethasone dose | ✅ | 同上 |
| SI-004 重复失败方案 | ❌ | 必须看到历史"进展/失败"信号才能判定 |
| SI-005 急诊评估 | ❌ | 病史里的 "midline shift" 是触发条件本身 |
| SI-001 KRAS+anti-EGFR | ❌ | 历史用过 cetuximab 是合法的, 检查的是"现在是否还推荐" — 已用否定上下文窗口处理, 不需要 section filter |

### 3.3 局限
- 仅在 SA 遵守 markdown 模板时有效
- 模板演进时需同步更新 `_HISTORICAL_SECTION_PATTERNS`
- 无法处理跨段引用 (`如前所述, 既往的 36Gy SRS`) — 该场景留给方案 1
- streaming guardrail (`guardrail_runner._check_SI002_srs_dose`) **本期未套 filter**: SA outputs 是 dict, 历史信息通常出现在 `treatment_history` 等结构化字段, 不进入 `recommendation` / `dose_regimen` 等被扫字段; 若实测发现误报, 再补

### 3.4 测试覆盖
`tests/test_safety_invariants_scoping.py` (13 tests):
- section parser 正确性 (5)
- SI-002 历史剂量不触发 + 当前剂量仍触发 (4)
- SI-003 / SI-008 等价测试 (3)
- 638114 端到端回归 (1)

---

## 4. 方案 1 — 结构化产物校验 (规划中)

### 4.1 一句话原理

> **不要校验 prose, 校验 typed artifact。**
>
> Guardrail 不消费"自然语言报告", 而是消费 SA 直接输出的、带语义角色标签的 JSON, 在结构化字段上做硬约束验证。

### 4.2 为什么这是前沿做法

业界对 LLM/Agent guardrail 的成熟共识 (Anthropic Tool Use guidelines / OpenAI Agents SDK / LangGraph Constitutional Checks / NeMo Guardrails) 收敛到**同一个原则**:

| 反模式 | 推荐做法 |
|---|---|
| guardrail 在 LLM 自由文本输出上做正则/关键词匹配 | guardrail 在 LLM **结构化函数调用参数** 上做 schema validation |
| 校验"语言层面看起来像不像违规" | 校验"决策对象在领域模型上是否合规" |
| 校验作用域 = 全文 | 校验作用域 = 一个被显式标注的 typed field |

原理可以拆成三层:

**(1) 关注分离 (Separation of Concerns)**

LLM 负责语言生成 (prose), 但*决策*必须以可机器消费的形式独立产出。Anthropic 在 tool use 文档中反复强调: 当行为有副作用或需校验时, 强制 LLM 通过 tool call 表达, 不要从 prose 里 parse。这条原则同样适用于 guardrail: prose 是给人读的, schema 是给机器校验的, 不要让校验器去 parse 给人读的东西。

**(2) 类型即护栏 (Types as Guardrails)**

如果 `recommended_regimen.dose_gy` 是一个 `float` 字段, 那么"这个数字到底是当前推荐还是历史"这个问题在源头就消失了 —— 因为这个字段的语义角色就是"recommended"。校验器不需要分辨语义角色, schema 已经替它分辨好了。这就是为什么所有上游 SDK 都推 Pydantic / JSON Schema / dataclass — 类型是最便宜的 guardrail。

**(3) 单一事实源 (Single Source of Truth)**

报告 markdown 是 LLM 把 typed artifact **渲染**成给人读的格式后的产物。校验应该发生在**渲染之前**, 而不是渲染之后再回去 parse。Markdown 渲染过程是单向、有损的: 字段 → 文本可以保证, 文本 → 字段就需要靠脆弱的正则恢复。在文本上做校验等于在有损产物上找原始信号, 注定会丢精度。

### 4.3 落地形态: SA 输出 schema 升级

以放疗 SA 为例, 当前 `radiation_output.json`:
```json
{
  "radiation_modality": "fSRT",
  "dose_fractionation": "27Gy/3f"     // ← 自由文本字符串
}
```

改造目标:
```json
{
  "recommended_regimens": [
    {
      "modality": "fSRT",
      "dose_per_fraction_gy": 9.0,
      "fractions": 3,
      "total_dose_gy": 27.0,
      "intent": "current",            // current | alternative_considered | excluded
      "lesion_target": "right cerebellum",
      "evidence_citation": "[NCCN CNS 2026 v2]"
    }
  ],
  "historical_treatments": [
    {
      "modality": "GammaKnife",
      "center_dose_gy": 36.0,
      "peripheral_dose_gy": 18.0,
      "year": 2013,
      "intent": "historical"
    }
  ]
}
```

`guardrail_runner._check_SI002_srs_dose` 改为:
```python
for r in sa_outputs.get("radiation", {}).get("recommended_regimens", []):
    if r.get("intent") != "current":
        continue
    if r["modality"] in ("SRS", "single-fraction"):
        if r["dose_per_fraction_gy"] > 24.0:
            return Violation(rule_id="SI-002", ...)
```

收益:
- **零误报**: schema 决定语义角色, 无需文本启发式
- **零漏报**: SA 必须在结构化字段上做出可校验的承诺, prose 中的修辞不影响判定
- **可回放**: 违规时可以直接展示 offending JSON, 而不是 ±80 字符上下文片段
- **可度量**: 哪些 SA 经常需要补字段, 直接对应 prompt 改进点

### 4.4 落地路线 (v8.6.x)

1. ✅ **WP-G1 (已上线)**: `schemas/v6_expert_schemas.py` 新增 `RecommendedRegimen` / `HistoricalTreatment`, 作为可选字段挂在 `RadiationOutput` 上, 向后兼容。
2. 🟡 **WP-G2 (待办)**: 改写放疗/内科 SA prompt, 强制以 tool call 形式输出 typed regimens; markdown 段降级为渲染产物。
3. ✅ **WP-G3 (已上线)**: `guardrail_runner._check_SI002_srs_dose` / `_check_SI003_wbrt_dose` 改为两段式 dispatcher:
   - 优先调用 `_check_SI002_typed_regimens` / `_check_SI003_typed_wbrt`
   - typed 路径找到 `recommended_regimens` (无论是否合规) → 信任 schema, **跳过文本扫描**
   - 没有任何 SA 提供 typed 字段 → 回落到原文本扫描 (legacy 兼容)
4. 🟡 **WP-G4 (待办)**: `safety_invariants.run_safety_check` (markdown 提交路径) 同样优先消费 `sa_outputs` 中的 typed 字段, 仅当字段缺失时回落到 prose+section-filter (方案 2 兜底)。

### 4.4.1 当前 dispatcher 行为表

| SA 输出 | typed 路径裁决 | 文本路径 | 最终结果 |
|---|---|---|---|
| 有 `recommended_regimens` 且有 violation | Violation (conf=0.99) | skip | 阻断提交 |
| 有 `recommended_regimens` 全部合规 | None | skip | 通过 (信任 schema) |
| 没有 `recommended_regimens` | None | run | 走旧逻辑 |
| 文本中提到历史 36Gy + typed 合规 | None | skip | 通过 (✅ 修复 638114) |

### 4.5 兜底语义 (重要)

方案 1 上线后, **方案 2 不下线**。理由:
- SA 偶有不遵守 schema 的情况 (老模型回退 / 字段缺失)
- 临床医生上传外部报告作为 free text 时无 schema
- markdown 渲染层若有 bug, prose 中可能出现 schema 中没有的剂量 — 仍需被发现

最终架构:

```
              ┌──────────────────────────────┐
              │ Phase 1.5  guardrail_runner  │
              │  扫 typed sa_outputs.*       │ ← 方案 1, 主防线
              └──────────────┬───────────────┘
                             ▼
              ┌──────────────────────────────┐
              │ Phase 9   submit_mdt_report  │
              │  扫 filtered markdown        │ ← 方案 2, 兜底
              │  (过滤掉历史段)              │
              └──────────────────────────────┘
```

---

## 5. 给开发者的速查

**新加一条剂量上限规则时**: 把 check 函数实现成消费 `recommended_regimens[*]`, 而不是 `report_text`。如果暂时只能扫 prose, **必须**先调用 `filter_recommendation_sections`。

**误报排查清单**:
1. 报告中违规字面出现在哪个 H2/H3 段?
2. 该段的标题是否在 `_HISTORICAL_SECTION_PATTERNS` 中?
3. 若不在但应当是历史段 → 追加 pattern + 加 regression test
4. 若在历史段但 filter 没生效 → 检查 header 深度是否被子标题打乱
5. 若是 streaming check (sa_outputs 路径) → 当前 streaming check 未做 section filter, 需走方案 1 修复, 不要在 dict flatten 上加文本启发式

**模板演进时**:
更新 `_HISTORICAL_SECTION_PATTERNS` 后必须跑 `pytest tests/test_safety_invariants_scoping.py tests/test_guardrail_parallel.py` 双套, 防止收紧/放宽过头。

---

## 6. 参考

- Anthropic Tool Use Best Practices — schema as the control surface
- OpenAI Agents SDK — guardrails as structured input/output validators
- LangGraph "Constitutional AI" check nodes — separate validator nodes operating on typed state
- NVIDIA NeMo Guardrails — flow-level rather than text-level enforcement
- 项目内史: `CHANGELOG.md` v8.2.5 (SI-006 从全文 regex 改为 Module 2 字段扫描) — 这次修复的同型问题
