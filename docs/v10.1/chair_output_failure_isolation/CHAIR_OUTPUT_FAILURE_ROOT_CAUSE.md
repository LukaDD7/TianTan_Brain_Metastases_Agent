# Chair 单字符退化定位

**VERIFIED** 七份历史 HTTP 200 回执的原始 `ChairSynthesis` 函数参数已有 250 个单字符值。整体判断 7/7、行动和理由各 35/35、专科处置理由 18/18 均为单字符。235 个值出现在 `minLength=1`、`pattern=\S` 的字段，15 个出现在普通字符串列表。七份原答都通过实际发送的 JSON Schema，都被生产 Runtime 拒收。Flash-B2 返回 HTTP 408，完成情况及用量为 **UNKNOWN**。 [历史实验](../CHAIR_CONTROLLED_EXPERIMENT.md) · [逐次验收](../CHAIR_OUTPUT_ACCEPTANCE_MATRIX.md)

## 原始字段交叉表

按 Unicode 码点统计 `len(value) == 1`。分母为收到的字符串数，省略和 `null` 不计入分母。`NonEmpty` 在发送体中的非空字符串分支均为 `type=string`、`minLength=1`、`pattern=\S`。列表项的 Schema 为 `type=string`。历史合成上下文仅发布了新建行动的 Schema，源码的采纳行动也继承 `coordination`。逐实例制表包含七个槽位、数组位置、原值、Python 注解、实际 Schema、直接与父级 Validator 结果、两端回执指纹。 [源码](../../../mdt_v10_multi/chair_schema.py) · [交叉脚本](../../../scripts/v10_1_chair_output_crosswalk.py)

| Field path | Python annotation | Wire Schema | 单字符 / 字符串 | 直接拒绝 / 单字符 |
| --- | --- | --- | ---: | ---: |
| `overall_assessment.statement` | `NonEmpty` | `minLength=1, pattern=\S` | 7/7 | 7/7 |
| `actions[].action` | `NonEmpty` | 同上 | 35/35 | 35/35 |
| `actions[].rationale` | `NonEmpty` | 同上 | 35/35 | 35/35 |
| `actions[].coordination` | `NonEmpty \| None` | 同上，另允许 null | 14/14 | 14/14 |
| `actions[].procedure` | `NonEmpty \| None` | 同上，另允许 null | 6/6 | 0/6 |
| `actions[].components[].name` | `NonEmpty` | 同上 | 7/7 | 0/7 |
| `specialist_dispositions[].rationale` | `NonEmpty` | 同上 | 18/18 | 18/18 |
| `specialist_dispositions[].difference` | `NonEmpty \| None` | 同上，另允许 null | 1/1 | 1/1 |
| `unresolved_issues[].missing_information` | `NonEmpty` | 同上 | 22/22 | 22/22 |
| `unresolved_issues[].why_it_matters` | `NonEmpty` | 同上 | 22/22 | 22/22 |
| `unresolved_issues[].how_to_obtain` | `NonEmpty` | 同上 | 22/22 | 22/22 |
| `unresolved_issues[].responsible_specialty` | `NonEmpty` | 同上 | 22/22 | 22/22 |
| `unresolved_issues[].decision_branch` | `NonEmpty` | 同上 | 22/22 | 22/22 |
| `no_action_reason` | `NonEmpty \| None` | 同上，允许 null，字段必填 | 2/2 | 2/2 |
| `actions[].risks[]` | `list[str]` 项 | 普通字符串 | 9/46 | 9/9 |
| `actions[].alternatives[]` | `list[str]` 项 | 普通字符串 | 5/27 | 5/5 |
| `actions[].prerequisites[]` | `list[str]` 项 | 普通字符串 | 1/17 | 1/1 |
| **合计** | | | **250** | **237/250** |

**VERIFIED** `procedure` 单字符为 `立`、`调`、`左`、`左`、`九`、`全`。七个成分名共有四个 `云`、三个 `折`。冻结 Validator 未扫描这两类字段。药名的 Pydantic 检查只要求有字母或数字，汉字通过。两条行动集合非空的 Pro 原答填了 `no_action_reason`，B1 为 `已`，C1 为 `[`。两者同时触发内容退化和行动条件冲突。 [Semantic Validator](../../../mdt_v10_multi/semantic.py) · [DrugComponent](../../../mdt_v10_multi/models.py)

## 推理与提交的边界

**VERIFIED** 七份回执均以 `tool_calls` 结束，普通 assistant content 为空。独立的 `reasoning_content` 长 5,043–22,874 字符，Provider 实报 1,091–5,565 reasoning tokens。函数参数长 401–5,315 字符，实报 completion 为 1,328–7,588 tokens，均低于 8,192。Flash-B1 为 1,908 completion tokens，其中 Provider 分别实报 1,698 reasoning tokens、209 text tokens。B1 整体判断为 `占`，两条行动和理由均退化，也缺专科处置。上述结果将故障定位到 Runtime 解析前已收到的字段文字，临床正确性仍为 **REQUIRES CLINICAL REVIEW**。

| 待区分机制 | 现有证据及观察条件 |
| --- | --- |
| **INFERRED** 强制工具路径与叙述约束的组合触发退化 | 原始约束两次输出 21 个单字符，放宽后两次的 165 个叙述值中为零。模型、临床上下文和系统提示相同。列表也随这一变化改善，说明问题可能蔓延到未受约束的字段。 |
| **INFERRED** 输出路径参与退化 | JSON Object 两种 Schema 均生成较长叙述，其中两份被输出上限截断。切换路径同时改变了 Schema 的携带方式。 |
| **UNKNOWN** 关键字各自的作用及 Provider 内部环节 | 两项关键字同时移除。现有回执无法区分正则解析、约束解码和模型对工具 Schema 的响应，也无法外推跨病例表现。 |
| **VERIFIED** 整稿仍有独立阻断 | B 的两份原答写出了完整叙述，但关联字段配对失败。原始合成快照另含一条遭规范稿检查拒绝的继承放疗观察。 |

Flash 在相同复杂任务下能提交完整叙述，且 B1 的推理用量低于两个 A 样本。若要进一步定位，信息量最高的对照是在同一强制工具路径内分别只移除 `pattern` 和只移除 `minLength`，并保留当前放宽组。另以没有损坏来源的合成交接独立验证整稿接纳。 [输出机制对照](CHAIR_OUTPUT_MODE_ABLATION.md) · [NonEmpty 对照](CHAIR_NONEMPTY_SCHEMA_ABLATION.md)

## 职责与恢复检查

- **VERIFIED** Chair 自拟行动可填写 `components[].name/route/formulation` 和 `procedure`。主席 Prompt 第 13 行也要求说明成分、途径及制剂。Pharmacy 收集患者实际用药线索并核对新增药物和操作，Chair 同时承担了拟议用药的结构化细节录入。最小职责调整是让 Chair 保留治疗意图和会改变临床抉择的操作名称，把已知上游药物结构通过精确采纳继承，并把独立新提议交给 Pharmacy 核实。仅去掉 `components` 会使当前代码失去这类药物核对目标，并让部分系统治疗进入 `undefined_regimen`。调整时需同步验证 Pharmacy 接收新提议、未核实仍阻断发布以及原稿治疗意图保留。 [主席 Prompt](../../../mdt_v10_multi/prompts/orchestrator.md) · [装配](../../../mdt_v10_multi/chair_assembly.py) · [Pharmacy 目标](../../../mdt_v10_multi/pharmacy.py)
- **VERIFIED** `no_action_reason` 的历史 Wire Schema 同时允许 null 且要求字段存在。可将缺省值设为 None，有行动时允许省略，空行动仍需有效理由，并保留对有行动却提供非空理由的拒绝。修改与确认见 [最小修复](CHAIR_MINIMAL_FIX_REPORT.md)。 [Schema](../../../mdt_v10_multi/chair_schema.py)
- **VERIFIED** 历史执行设置 `allow_structure_retry=False`、`max_recovery_requests=0`。0/7 为首答接纳，另有一次 HTTP 408。历史结构修复和语义恢复为 **NOT RUN**。本轮字段级修复与恢复稿接纳单列计数。 [历史运行入口](../../../scripts/v10_1_chair_real_validation.py) · [恢复验证](CHAIR_RECOVERY_VALIDATION.md)

## 复现

历史目录为 `workspace/traces/v10_1_chair_real_validation_20261204`。脚本根据历史冻结 manifest 核验加载的源码和计划，逐槽匹配规划请求、实际发送回执、响应原始字节、工具参数以及逻辑请求 ID，随后用冻结 Validator 离线重算并比对留档结果。命令的最后一项须为新的输出目录。本地新实验的 `crosswalk/` 和脱敏讨论包保存 `field_crosswalk.tsv`、`field_crosswalk.json` 和 `summary.json`。

```bash
historical_chair="workspace/traces/v10_1_chair_real_validation_20261204"
PYTHONPATH="$historical_chair/python-deps" /opt/anaconda3/envs/tiantan_mac/bin/python \
    scripts/v10_1_chair_output_crosswalk.py "$historical_chair" /tmp/chair-crosswalk-reproduction
```
