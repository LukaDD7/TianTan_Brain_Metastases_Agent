# MDT Clean Core · R0 临床证据环境

一次会诊对应一份本地授权清单。R0 可独立提供患者病历、检索医学证据、读取许可原文、绑定引证及回放实际工具调用。安装 Python 3.10 或更新版本即可运行。 [中文开发报告](DEVELOPMENT_REPORT.md) · [实际合成输入和工具返回](synthetic-io.json)

独立专科入口和受控实验见 [R1a 影像科](r1a/README.md) · [R1b 原发肿瘤内科](r1b/README.md)。

六科独立入口、阶段协作、主席综合、医院研究报告和本地回放见 [R1c / R2](r2/README.md)。

Track B 更新了模型配置、各科临床推理与交付方式，并在两例合成病例上复验六科及主席。 [Track B PI 审阅报告](TRACK_B_PI_REPORT.md)

Track B.1 复验事实确定性、证据适用性、数值依据与行动条件。 [Track B.1 中文审阅索引](b1/README.md)

Track C 将专科、主席、独立审核与修订放到真实运行中验证，并保留部分交付和临床问题。 [Track C 中文 PI 审阅索引](c/README.md)

## 运行和调试

从仓库根目录执行。合成清单引用仓内已有的 V10.1 合成原文，以便使用同一材料对照。

```bash
mkdir -p workspace/traces
run_dir="$(mktemp -d workspace/traces/mdt-r0.XXXXXX)"
fixture=mdt_clean_core/tests/fixtures/synthetic_consultation.json
python -m mdt_clean_core "$fixture" \
  --call search_patient '灌注' --call search_evidence 'field map' \
  --output "$run_dir/receipt.json"
python -m mdt_clean_core "$fixture" --replay "$run_dir/receipt.json"
```

终端显示片段数、调用数和回放状态。回执写入新文件，权限为 `0600`。回放按同一授权清单重新运行工具，并核对快照、披露顺序、返回值和原文区间。运行回归使用 `python -m pytest -q mdt_clean_core/tests`。

```python
from mdt_clean_core import Environment, tool_definitions

env = Environment("mdt_clean_core/tests/fixtures/synthetic_consultation.json")
initial_input = env.model_input()
model_tools = tool_definitions()
hit = env.search_evidence("field map")["matches"][0]
passage = env.read_evidence(hit["source"])
citation = env.binding(passage["source"])
```

`model_input()` 提供许可病历原文和医学证据目录。应用用 `tool_definitions()` 注册下表四个工具，用 `call_tool(name, arguments)` 执行模型提交的参数。一次独立会话使用一个 `Environment` 实例。

| 工具 | 唯一参数 | 实际返回 |
| --- | --- | --- |
| `search_patient` | `query` | 病历命中原文的预览、文档标题和来源句柄 |
| `read_patient` | `source` | 病历来源的完整许可片段，可接续相邻片段 |
| `search_evidence` | `query` | 医学证据命中预览、题录及来源句柄 |
| `read_evidence` | `source` | 医学证据的完整许可片段，可接续相邻片段 |

检索使用原文词语，精确短语优先，也支持同一片段内的空格分隔关键词。每次最多显示五条命中，每条预览最多 420 字符。可按标题直接读取目录来源，也可用相邻句柄继续读取多页原文。`binding()` 由宿主调用。病历来源的初始交付或读工具的完整返回可建立绑定。证据搜索预览用于定位，读到完整片段后才可绑定。

## 授权清单和原文

- 顶层记录 `consultation`、`patient_key`、`clinical_as_of`、`knowledge_cutoff`、`patient_sources` 和 `evidence_sources`。操作者选定清单、核验题录和日期，并确保来源分类正确。模型入口只接收临床视图和工具定义。 [合成清单](../../mdt_clean_core/tests/fixtures/synthetic_consultation.json)
- 每项登记 `title`、`path`、原始 UTF-8 字节的 `sha256`、该版原文的 `available_at`。相对路径以清单为基准。`range: [start, end]` 使用 Unicode 字符的左闭右开区间，省略时授权整个原件。病历项须携带同一 `patient_key`。证据的 `type` 可用 `guideline`、`paper`、`label`、`database` 或 `synthetic`，可附 `published_at` 和 `citation`。
- 病历按 `clinical_as_of` 筛选，证据按 `knowledge_cutoff` 筛选。年月记到期末，含截止日。设置截止日时，未知可得时点或超出边界的来源留在回执的保留记录。时点以显式 `null` 留空的历史档案只可按既有权限做原样开发回放。
- 私有回执保留原文位置、身份、实际返回范围和摘要。搜索命中跨工具分页时，预览可包含相邻文字，仍受同一许可区间限制。摘要核对的是登记版本的字节及转录完整性，题录权威性和本地登记授权依赖操作者。完整病历和回执保存在授权目录。临床判断继续要求独立审核和人工审核。
