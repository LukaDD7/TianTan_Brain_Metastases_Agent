# MDT Clean Core · R1c / R2

六个专科可独立分析同一授权快照。会诊入口按临床依赖传递正文，由 MDT 主席综合决策。Markdown 研究稿保留医院报告骨架，标记 `REQUIRES CLINICAL REVIEW` 和正式独审待完成状态。 [Track B PI 审阅报告](../TRACK_B_PI_REPORT.md) · [R2 历史 PI 报告](PI_REPORT.md) · [R2 独立技术审计](INDEPENDENT_AUDIT.md) · [R2 合成实测对照](SYNTHETIC_COMPARISON.md)

## 运行

从仓库根目录执行。使用 Python 3.10 以上版本以及 `httpx` 和 `markdown-it-py`。真实调用使用项目 Boyue 配置 `BOYU_API_BASE=https://apicz.boyuerichdata.com/v1` 和现有 `BOYU_API_KEY`。下例使用仓内合成清单。

```bash
mkdir -p workspace/traces
r2_dir="$(mktemp -d workspace/traces/mdt-r2.XXXXXX)"
r2_manifest=mdt_clean_core/tests/fixtures/synthetic_oncology.json
python -m mdt_clean_core.specialist molecular_pathology "$r2_manifest" \
  --out "$r2_dir/molecular" --send-to-boyue
python -m mdt_clean_core.mdt "$r2_manifest" \
  --out "$r2_dir/consultation" --send-to-boyue
python -m mdt_clean_core.mdt "$r2_manifest" --replay "$r2_dir/consultation"
```

| 独立入口的角色参数 | 主要交付 |
| --- | --- |
| `imaging` | 逐灶观察、解释、临床影响与不确定性。 [提示](../../../mdt_clean_core/imaging_prompt.md) |
| `primary_oncology` | 实际暴露、分区室疗效、系统治疗路径及其适用条件。 [提示](../../../mdt_clean_core/primary_oncology_prompt.md) |
| `molecular_pathology` | 标本、检测结论、治疗解释及会改变路径的补充检测。 [提示](../../../mdt_clean_core/molecular_pathology_prompt.md) |
| `neurosurgery` | 责任病灶和评估时效、局部处理路径、围术期条件。 [提示](../../../mdt_clean_core/neurosurgery_prompt.md) |
| `radiation` | 既往照射、靶区、放疗方式和再照射所需资料。 [提示](../../../mdt_clean_core/radiation_prompt.md) |
| `oncology_pharmacy` | 实际药品对账、个体给药安全和与操作的协作。 [提示](../../../mdt_clean_core/oncology_pharmacy_prompt.md) |
| `chair` | 状态与时间线、综合判断、行动顺序、实质分歧和安全限制。独立调用收到 P/E。会诊调用同时收到六科意见。 [提示](../../../mdt_clean_core/chair_prompt.md) |

Track B 默认使用 `deepseek-v4-pro`、Thinking enabled、温度 0、Markdown 正文、每次模型答复上限 32,768 tokens、每个角色最多 12 个会话轮次。单次网络等待默认 420 秒，可用 `--timeout` 调整。冻结 R2 使用 `deepseek-v4.1-flash`、Thinking disabled 和 8,192 tokens。`--model`、`--thinking`、`--max-tokens` 和 `--max-turns` 可分别调整。会诊的 `--role-model ROLE MODEL` 可重复指定单科模型，主席专用的 `--chair-model`、`--chair-thinking`、`--chair-max-tokens` 和 `--chair-format` 优先应用。`--format json` 使用相同临床区块的正文字段。

默认 `--evidence full` 在首发提供所有许可原文。`--evidence catalog` 提供完整目录，角色可调用 `read_evidence(source)`。会诊用 `--preload-evidence ROLE TITLE` 为指定角色预载许可目录中该标题的正文，可重复设置。独立运行对应参数为 `--preload-evidence TITLE`。采用预载的角色首发仍可看到其余许可条目的题录，并按需读原文。历史快照若经授权且缺时点，显式传 `--archived-snapshot`。

## 交接和报告

影像、内科、分子病理先并行，神外和放疗随后并行，药学和主席依次完成。默认 `--opinions all` 交接全部前序正文。Track B 两例复验使用 `--opinions focused`，向神外和放疗交接影像意见，向药学交接内科、神外及放疗的候选路径和实施条件。主席接收六科完整意见。每个角色各建 R0 会话，开跑前核对授权快照相同。模型在 `patient_sources`、`medical_evidence` 和 `specialist_opinions` 分别看到完整许可病历、证据和专科意见。P/E 引证须对应本角色实际收到的原文。

全文模式使用较短的来源标识。程序无损编码原 R0 句柄的后缀，按实发片段精确核对，再写入正式绑定。目录模式沿用 R0 句柄和同一会话内实际读取记录。报告末尾按正文中出现的标识列出处、原文区间及相应角色回执。

可辨认分节进入报告和意见交接。单一外层 JSON 围栏可确定性移除，原答保留。冲突分节、占位符和不可解析答复在状态中可见。失败时，报告保留其他角色内容，并列出受影响的判断。退出码 0 表示正文与引证标识检查通过。部分交付或来源待核时仍会保存报告，退出码为 1。

## 回执与回放

| 文件 | 用途 |
| --- | --- |
| `report.md` | 主席行动计划、六科独立正文、审核状态及来源索引。 |
| `system.json` | 本次快照、角色状态、产物摘要和实时时长。 |
| `<role>/trace.jsonl` | 实发请求、原始回复、工具调用、实报用量和传输结果。 |
| `<role>/environment.json` | 授权快照、原文范围与该角色 R0 工具记录。 |
| `<role>/result.json` 与 `analysis.md` | 正文、字段缺席及引证绑定。收到非空原答时保存独立阅读稿。 |

回放使用运行时的同一清单和代码版本，核对角色产物、实发 P/E 与意见逐项一致，再在本地复跑确定性工具、验证患者和证据引证并重组报告。回放会列出因运行时异常缺少完整回执的角色。历史运行原件和真实病例审阅索引留在授权目录。

```bash
python -m pytest -q mdt_clean_core/tests
```
