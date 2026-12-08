# R1b 原发肿瘤内科 Agent

在 R0 授权快照内分析治疗史与实际暴露、各区室疾病状态、治疗候选路径、实施条件与关键不确定性。每次调用建立独立会话，产物标记为 `REQUIRES CLINICAL REVIEW`。复现本页实验请使用 R1b 基准提交。 [PI 审阅报告](REPORT.md) · [R1b 运行提示](https://github.com/LukaDD7/TianTan_Brain_Metastases_Agent/blob/d3f404c22be62eb100550598d775de73f2c1329f/mdt_clean_core/primary_oncology_prompt.md) · [合成病例实测输入与原答](synthetic-io.json)

## 运行合成病例

从仓库根目录执行。使用 Python 3.10 以上版本和项目依赖中的 `httpx`、`markdown-it-py`。真实模型调用使用项目 Boyue 配置 `BOYU_API_BASE=https://apicz.boyuerichdata.com/v1`，凭据来自 `BOYU_API_KEY`。

```bash
mkdir -p workspace/traces
r1b_dir="$(mktemp -d workspace/traces/mdt-r1b.XXXXXX)"
r1b_manifest=mdt_clean_core/tests/fixtures/synthetic_oncology.json
python -m mdt_clean_core.primary_oncology "$r1b_manifest" \
  --out "$r1b_dir/d" --send-to-boyue
python -m mdt_clean_core "$r1b_manifest" --replay "$r1b_dir/d/environment.json"
```

| 组 | 首发资料 | 答复 |
| --- | --- | --- |
| A | 许可 P/E 全文 | 五节自然语言 |
| B | 许可 P/E 全文 | 五个 JSON 正文字符串 |
| C | 许可 P 全文和 E 目录，按目录读取 E | 五节自然语言 |
| D，默认 | 许可 P 全文和 E 目录，按目录读取 E | 五个 JSON 正文字符串 |

可用 `--group A` 在同一合成清单上复现全量对照，另设输出目录。默认配置为 `deepseek-v4.1-flash`、Thinking disabled、temperature 0、每次答复最多 6144 tokens、最多 10 次模型请求。用 `--model`、`--thinking`、`--max-tokens`、`--max-turns` 和 `--timeout` 调整配置，用 `--prompt` 加载实验提示。C/D 默认仅开放 `read_evidence(source)`。旧实验的搜索配置用 `--allow-evidence-search` 复现。获准使用的历史档案若保留空时点，显式启用 `--archived-snapshot`。真实病例使用对应的授权清单与模型端点。

## 回执与复核

| 文件 | 内容 |
| --- | --- |
| `analysis.md` | 供研究审阅的正文。若收到截断或格式异常的非空答复，保留相应可读内容。 |
| `result.json` | 终止状态、识别出的正文、实际送达来源及引证绑定结果。 |
| `trace.jsonl` | 实发请求、原始服务端响应、工具结果、实报用量及耗时。 |
| `environment.json` | R0 快照与工具回执，可在本地回放。 |

终端输出运行状态、五节识别状态和来源核对结果。退出码 0 表示三项工程检查通过。医生审阅时仍要核实临床判断与引用原文的关系。运行文件写入新建的本地私有目录，真实病例原答、清单与回执留在获准目录。

```bash
python -m pytest -q mdt_clean_core/tests
```

影像科仍可独立运行，在授权合成病例上复查原入口。 [R1a 运行说明](../r1a/README.md)
