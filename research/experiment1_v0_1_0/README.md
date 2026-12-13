# TTBM Experiment 1 · 冻结设计 v0.1.0

本目录实现单病例事实抽取、来源定位、局部修复、私有记录展平及 S01–S10 统计。复用仓库的 Boyue adapter 和 MDT 原文 span reader。协议与 schema 和提供的两份原件及 ZIP 副本逐字节一致。 [冻结协议](PROTOCOL_CN.md) · [固定 schema](clinical_extraction.schema.json)

历史 pilot 已完成离线复算，S10 技术门槛未通过。源包含直接标识符，真实病例外发已暂停。重启后用无病例内容的合成调用验证了准确模型 ID、完整抽取 wire 和局部修复 wire。 [可行性报告](outputs/pilot/feasibility_report.md) · [技术质控](TECHNICAL_QC.md) · [来源范围](SOURCE_SCOPE.md) · [发布清单](MANIFEST.json)

## 离线复现

以下命令从研究分支的仓库根目录执行。使用本项目 Python 环境及已有的 jsonschema、Pydantic、httpx、pytest 依赖。

```bash
TTBM_PYTHON=/opt/anaconda3/envs/tiantan_mac/bin/python
TTBM_DATA_ROOT=/path/to/authorized/source-checkout
TTBM_HISTORICAL_RUN="$TTBM_DATA_ROOT/workspace/traces/experiment1_v0_1_0/run"

"$TTBM_PYTHON" -m pytest -q research/experiment1_v0_1_0/tests
"$TTBM_PYTHON" -m research.experiment1_v0_1_0.pipeline inventory \
  --root "$TTBM_DATA_ROOT" --archive-root "$TTBM_DATA_ROOT/workspace/traces"
"$TTBM_PYTHON" -m research.experiment1_v0_1_0.pipeline analyze \
  --run-dir "$TTBM_HISTORICAL_RUN" --scope smoke
"$TTBM_PYTHON" -m research.experiment1_v0_1_0.pipeline analyze \
  --run-dir "$TTBM_HISTORICAL_RUN" --scope pilot
```

复算读取冻结队列及本地候选与回执。聚合 CSV 同步写入 `analysis_private/pilot/aggregates.private.csv`。外部复核可以在隔离位置指定 `--public-dir` 生成脱敏聚合及自动报告。发布版中文报告补充了原文回查与历史调用的限制。真正的 `--scope cohort` 需要全队列运行清单。

## 申请获批后重跑

在医院批准的脱敏源包和端点上使用新的授权私有目录。使用现有 adapter 的凭据配置。先做不含病例的 Provider 探针。

```bash
"$TTBM_PYTHON" -m research.experiment1_v0_1_0.pipeline preflight \
  --out-dir "$TTBM_APPROVED_RUN_ROOT/preflight"
```

下列变量指向获批材料。`TTBM_APPROVED_DATA_ROOT` 保持两个 field packet 目录和配套 manifest 的结构。`TTBM_APPROVED_ARCHIVE` 指向获批的技术 smoke ZIP。`TTBM_HOSPITAL_APPROVAL` 在本地记录批准依据。技术 smoke 与 pilot 分别分析，技术门槛通过后才进入下一阶段。

```bash
"$TTBM_PYTHON" -m research.experiment1_v0_1_0.pipeline run \
  --root "$TTBM_APPROVED_DATA_ROOT" --run-dir "$TTBM_APPROVED_RUN_ROOT/run" \
  --stage smoke --source-mode archive --archive-zip "$TTBM_APPROVED_ARCHIVE" \
  --count 5 --seed 20261213 --model deepseek-v4-pro --max-output-tokens 32000 \
  --authorization-basis "$TTBM_HOSPITAL_APPROVAL"

"$TTBM_PYTHON" -m research.experiment1_v0_1_0.pipeline analyze \
  --run-dir "$TTBM_APPROVED_RUN_ROOT/run" --scope smoke

"$TTBM_PYTHON" -m research.experiment1_v0_1_0.pipeline run \
  --root "$TTBM_APPROVED_DATA_ROOT" --run-dir "$TTBM_APPROVED_RUN_ROOT/run" \
  --stage pilot --source-mode field_packets \
  --seed 20261213 --model deepseek-v4-pro --max-output-tokens 32000 \
  --authorization-basis "$TTBM_HOSPITAL_APPROVAL"

"$TTBM_PYTHON" -m research.experiment1_v0_1_0.pipeline analyze \
  --run-dir "$TTBM_APPROVED_RUN_ROOT/run" --scope pilot
```

pilot 默认从冻结名单抽取至多 45 例。在 S10 原文回查、抽取可靠性、授权及预算均满足后，使用相同运行参数执行 `--stage full`，再执行 `analyze --scope cohort`。继续使用历史参数回放时，保留原来源、原回复和病例级材料在授权私有目录。

## 私有复核材料

- `manifest.private.json`、`queues/`、`source_manifests/` 保存队列、抽样和执行身份。
- `cases/` 保存输入快照、实发请求、Provider 回执、失败与恢复状态、候选及原文字符位置。
- `analysis_private/pilot/tables/` 保存病例 manifest 和十张来源绑定的记录表。`episode_linkage.private.json` 保存 S04、S05、S06 和 S09 的程序配对及失败原因。
- `quality/` 保存 S10 技术门槛、随机记录回查、固定原文片段漏抽回查和 PI／医生待审索引。

程序核对 schema、来源段落、原文逐字定位、日期格式和精度。临床语义仍待审。 [技术质控](TECHNICAL_QC.md)
