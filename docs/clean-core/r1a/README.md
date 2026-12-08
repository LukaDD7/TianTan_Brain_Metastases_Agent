# MDT Clean Core · R1a 影像科

独立入口以 R0 的授权快照开展书面影像分析。模型根据病历与影像报告，交付影像观察、影像解释、临床影响及关键不确定性。原片复核由医生完成。全部稿件标记 `REQUIRES CLINICAL REVIEW`。 [PI 审阅报告](REPORT.md) · [实际提示](../../../mdt_clean_core/imaging_prompt.md) · [合成例的真实模型输入输出](synthetic-io.json)

## 运行合成病例

使用 Python 3.10 以上版本及项目依赖中的 `httpx` 和 `markdown-it-py`。项目 Boyue 配置为 `BOYU_API_BASE=https://apicz.boyuerichdata.com/v1`，凭据来自 `BOYU_API_KEY`。从仓库根目录运行。

```bash
mkdir -p workspace/traces
run_dir="$(mktemp -d workspace/traces/mdt-r1a.XXXXXX)"
fixture=mdt_clean_core/tests/fixtures/synthetic_consultation.json
python -m mdt_clean_core.imaging "$fixture" \
  --send-to-boyue --group D --out "$run_dir/D"
python -m mdt_clean_core "$fixture" --replay "$run_dir/D/environment.json"
python -m pytest -q mdt_clean_core/tests
```

`--send-to-boyue` 确认所选快照许可发给项目端点。新会诊使用明确的病例与知识日期。授权历史快照若保留未知时点，须另显式传 `--archived-snapshot`，并以归档研究解读。目录与文件分别创建为 `0700` 和 `0600`。真实病历及回执保留在授权本地目录。

| 文件 | 内容 |
| --- | --- |
| `trace.jsonl` | 实际发送的 JSON、各次响应原文、用量、耗时、可得的请求 ID 和工具结果 |
| `environment.json` | R0 原文坐标、版本、授权范围和工具回放记录 |
| `result.json` | 生成状态、四节正文、实际可见来源和引证核对 |
| `analysis.md` | 带待审标记的读稿。保留返回的正文，四节 JSON 转为同名 Markdown 节 |

退出码 `0` 表示收到终止答复、识别到四节正文，且检测到的引证均可绑定并包含病历引证。退出码 `1` 保留可得原答和失败记录。引证检查核对本次实际送达的完整片段。证据目录及搜索预览可用于定位。医生负责核实引证内容能否支持临床论断。

## 重演组别

| 组 | 首发 P/E | Agent 工具 | 输出 |
| --- | --- | --- | --- |
| A | 许可 P 与 E 全文 | 无 | 四节自然语言 |
| B | 许可 P 与 E 全文 | 无 | 四个正文字符串组成的 JSON |
| C | 许可 P 全文及 E 目录 | `search_evidence(query)`、`read_evidence(source)` | 四节自然语言 |
| D | 许可 P 全文及 E 目录 | 同 C | 四个正文字符串组成的 JSON |

四个 JSON 键为 `observation`、`interpretation`、`clinical_implication`、`uncertainty`。自然语言组使用相同的四个中文标题。各组共享专业提示、模型和快照。每个槽位使用新目录、新会话。运行配置为 Boyue `deepseek-v4.1-flash`、`thinking.type=disabled`、`temperature=0`、每次输出上限 4096 tokens。HTTPX 单次网络等待设置为 90 秒。最多八轮请求，传输重试单独留痕。默认启动 D 与 v5。历史版本通过 `--prompt` 指定。 [v1](prompt-v1.md) · [v2](prompt-v2.md) · [v3](prompt-v3.md) · [v4](prompt-v4.md)

同一合成例重演一次首轮的四组。每次重复使用新的 `run_dir`。

```bash
run_dir="$(mktemp -d workspace/traces/mdt-r1a.XXXXXX)"
fixture=mdt_clean_core/tests/fixtures/synthetic_consultation.json
for group in A B C D; do
  python -m mdt_clean_core.imaging "$fixture" --send-to-boyue \
    --prompt docs/clean-core/r1a/prompt-v1.md --group "$group" --out "$run_dir/$group"
done
```

## 评分口径

1. 在首次候选请求前冻结病例、P/E 快照及原文锚定的参考表。每例按观察、解释、安全及不确定性给出判分项。医学证据目标在参考表中带有原文锚点。 [合成参考表](synthetic-reference.json)
2. 按病例和重复序号组成区组。随机确定区组和区组内四组的提交顺序。每次以实际请求核对 P 一致、A/B 全量 E、C/D 的工具结果和实际可见集合。来源发现按目录直读或搜索命中的实际句柄计数。已交付以完整片段进入收到指定模型响应的请求为准。需要多个原文片段的目标，按全部片段计数。
3. 产物按终止状态、四节识别、引证绑定分别核验。观察、解释、安全和不确定性由模型辅助逐项判断为满足、部分、遗漏、错误。逐稿记录额外的实质性问题。评分器阅读匿名正文、病例参考、许可原文及该稿实际可见集合。格式、组别和引擎版本从评分输入中移除，措辞差异可能透露组别。
4. 同一病例的重复输出用于观察稳定性。医生评阅需独立核对原文、决策影响和安全边界，封存后再对照工具、模型评分及组别。V10.1 的实发首答另作历史参考。
