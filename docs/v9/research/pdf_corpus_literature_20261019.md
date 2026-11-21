# 医学与肿瘤Agent研究如何处理原始PDF文献库

检索与核查日期：2026-10-19（Asia/Shanghai）。这是围绕本项目问题的定向方法调研，不是系统综述。重点比较原始PDF如何进入系统、哪些内容被保留或转换、检索与原文阅读如何结合。研究期刊包含Nature Cancer、Nature Medicine、Cancer Cell，以及npj Digital Medicine、Communications Medicine、npj Precision Oncology；不把这些期刊视为同一层级。

资料以正式论文Methods/STAR Methods为主，另定位两项作者代码库，未安装或运行他人系统。个别出版社/PMC直接打开间歇失败，使用同一论文的可访问出版社页与Methods检索结果交叉核对；不把搜索摘要当成已完成全套补充材料审计。未新增本项目API调用或修改runtime。

## 逐项方法证据

### 1. Nature Cancer，2025：肿瘤自主Agent

Ferber等，2025-06-06。DOI：[10.1038/s43018-025-00991-6](https://www.nature.com/articles/s43018-025-00991-6)。定位：Methods的Information extraction and data curation from PDF files、Embedding creation and indexing、Agent composition: retrieval and response generation。

论文采用GROBID将PDF转TEI/XML，清洗后以JSONL保存文本与元数据。指南文本按128/256/512 tokens、重叠50 tokens建立Chroma向量索引；子问题检索后重排并组织引用。重要限制是先做主题过滤，且删除解析损坏的图表，并非完整多模态PDF保真读取。对本项目可借鉴结构解析、子问题检索与来源标记，不能照搬丢弃坏表。作者代码：[LLM_RAG_Agent](https://github.com/Dyke-F/LLM_RAG_Agent)，已核对preprocess_sources.py及rag_config.py入口；当前main不等同于锁定论文版本的复现。

### 2. npj Digital Medicine，2024：HCV指南格式消融

Kresevic等，2024-04-23。DOI：[10.1038/s41746-024-01091-y](https://www.nature.com/articles/s41746-024-01091-y)。定位：Methods的Ablation study、Experiments 1–5；Results的Output accuracy analysis。

PyPDF2转TXT后，研究依次加入人工清洗、图像表格转CSV、再转文字列表与统一章节结构；整份整理后的指南放入上下文，并未使用切块检索。原始TXT情境准确率67%，整理结构后90%；测试仅20题、各重复5次。它支持“表示方式会影响结果”，不能当作今天模型的通用提升率，也不能把最终99%全部归因于PDF解析。

### 3. Communications Medicine，2025：ACR影像指南

Yao等，2025-08-04。DOI：[10.1038/s43856-025-01061-9](https://www.nature.com/articles/s43856-025-01061-9)。定位：Methods的Optimization of zero-shot prompt engineering and fine-tuning methods。

下载224份指南PDF叙述文件，用Unstructured IO转纯文本，切成3380块，每块1119–2048字符；比较BM25及多种embedding检索器。此处单位是字符，不是token。最终影像推荐还结合主题分类与程序映射，不应把整体结果归为PDF RAG单一收益。该文未在这段方法中展示独立的表格/原页图像检索路径，不能据此声称表格已经保真。

### 4. Nature Medicine，2026：HemaGuide

2026-06-30。DOI：[10.1038/s41591-026-04494-4](https://www.nature.com/articles/s41591-026-04494-4)。定位：Methods的Knowledge-base architecture for guidelines and SOP repositories、Agent orchestration of guideline mode。

指南与机构SOP被整理为按病种、风险和治疗线分层的文本决策流程，整条相关流程进入上下文，并要求说明经过的节点。复杂病例另结合病例记忆和文献。它不是“全部原始PDF自动读取”的证明。适合借鉴可审阅的方案前提和治疗线结构，但应作为全文库之上的派生视图，不能取代原始库；流程节点也不意味着全部临床判断交给Python硬编码。

### 5. Cancer Cell，2026：精准肿瘤治疗推荐

Jun等，2026-01-15在线发表。DOI：[10.1016/j.ccell.2025.12.017](https://doi.org/10.1016/j.ccell.2025.12.017)。定位：STAR Methods的context数据库构建、Entity extraction and tokenization、Dense and hybrid retrieval；[PMC版本](https://pmc.ncbi.nlm.nih.gov/articles/PMC12811686/)。

研究比较FDA标签PDF所提取适应证文本与MOAlmanac结构化知识，采用FAISS语义检索和BM25关键词重排，并显式处理适用范围外的问题。这个任务主要是病种/标志物对应治疗，不等于完整剂量、DDI或脑转移方案验证。本项目可借鉴“原文＋结构化关系＋混合检索”，不能把适应证抽取代替药学实施审查。作者代码：[rag-llm-cancer-paper](https://github.com/hjjshine/rag-llm-cancer-paper)；README保留早期题名，以正式发表DOI识别论文。

### 6. npj Precision Oncology，2025：CanRisk-DB

DOI：[10.1038/s41698-025-01161-8](https://www.nature.com/articles/s41698-025-01161-8)。定位：Methods的File parsing、Multimodal chunk construction、RAG construction。

MinerU分开抽取正文、图和表；Tesseract校正表格方向，TableStructureRec转Markdown/HTML。图表与前后各两段文字一起生成检索用摘要，再结合LightRAG。研究对象是癌症风险资料抽取，并非处方决策。值得借鉴图表独立处理和邻接上下文；对本项目，模型生成摘要只能作检索入口，剂量或阈值仍须回原表核验，不能把视觉模型复核视为医生验证。

## 这些研究没有替我们证明什么

- “全部PDF收进来”“可搜索正文”“可解释每张表”“能生成可靠治疗建议”是不同验收目标。
- 论文使用的chunk大小和检索top-k不能直接当成中文脑转移指南的最优参数；words、characters、tokens必须分清。
- 经整理的指南/流程图与原文检索是可组合的两类表示；不必在RAG和Agent阅读之间二选一。
- 有研究删除坏表或只抽取特定章节，这与用户要求完整访问的边界不同，不能直接复制其语料删减策略。
- 以上未证明让SA无界浏览主机PDF目录优于受控检索，也未证明GraphRAG优于普通混合检索。对33篇文献，是否采用图谱应经消融再决定。

## 对本系统的建议——以下为工程推导，非某篇论文已验证的结论

保留当前完整PDF库与33篇618页登记；原始PDF、逐页图像和源hash作为不可替代的底层。构建两类派生表示：

1. **可回源的全文表示**：标题/段落/整表/脚注/流程图节点，保存document/page/bbox/文本hash；失败页仍可打开原图，不能因解析失败从目录中消失。
2. **可核对的临床关系**：病种、线次、分子条件、方案组件、停复药前提、监测、证据等级、适用时间。每条关系链接原段/原表；临床解释由SA完成，Python校验结构与溯源。

全文表示经词法＋跨语言向量召回、必要重排后提供给SA。SA拥有目录、搜索、章节/邻页/整表读取和原页图像工具，自主选择路线。普通段落可自动解析，剂量/阈值、跨页表和冲突抽取应回原页；“全量接入”不以医生先选定一小批段落为前提。

```mermaid
flowchart LR
    PDF[完整原始PDF库] --> Parse[正文 表格 图像 版式解析]
    Parse --> Text[全文和结构索引]
    Parse --> Relations[方案条件等派生关系]
    PDF --> Page[原页与邻页读取]
    Text --> Retrieve[词法与语义检索]
    Relations --> Retrieve
    Retrieve --> SA[专科与药学SA]
    SA --> Page
    Page --> SA
    SA --> Claims[绑定原文的CitedClaim]
    Claims --> Audit[程序溯源与独立临床审计]
```

解析器候选可包含GROBID、MinerU及此前方案中的Docling，但本次没有在我们的中文扫描指南上运行比较，不能宣布任何一个最好。建议用普通正文、多栏、扫描表、跨页表、流程图各选样页，比较关键数字/单位/否定词、行列归属、脚注关联及物理回源，再确定组合。

## 后续评估设计

先把回执定位、去重返回和名称归一误报修好，并在各实验臂固定同一harness与模型。之后比较：

| 实验臂 | 用途 |
|---|---|
| 现有26页块 | 当前选择范围基线 |
| 全618页原生文本/OCR＋词法检索 | 分离完整覆盖的收益 |
| 全文版式/表格表示＋混合检索 | 分离表示与检索的收益；必要时进一步拆臂 |
| 上述能力＋SA原页/邻页阅读 | 检查主动阅读的额外收益与成本 |

由医生确认包含表格、剂量前提、DDI、线次/人群不适用、版本冲突与无答案的问题集；分别测页面覆盖、关键表格字段正确率、证据Recall@k、引用是否真的支持结论、错误断言率、漏项、延迟和token成本。原型9个查询有命中不是临床召回率。医生全文集也不能替代缺失的药品标签或患者检验信息。

此建议细化了现有full_corpus_rag_v1草案，不改写已冻结contract，也不声称生产RAG已上线。下一轮实施应另列明确版本diff与验收。
