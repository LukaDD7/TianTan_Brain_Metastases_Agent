# 共享完整PDF证据库实施Plan与算法契约

2026-10-19，TTBM-FULL-CORPUS-RAG 1.0.0-rc.1。状态：编码前冻结。承接draft.1与10月19日论文调研；不改写旧contract。工程迭代rc1.engineering.6，报告payload3.0.0及临床contract1.0.0-rc.1保持不变。

## 版本语义diff

| 项 | Before | After |
|---|---|---|
| 运行证据profile | 显式26选页manifest或旧库 | 增加doctor-full-v1共享profile；默认CLI auto在本地完整库安装后启用，显式旧manifest优先且保持可回放；legacy可回退 |
| 医生库覆盖 | 10篇26页块 | 全33篇618页、逐页native/OCR记录与原PDF读取入口；没有人工页码白名单 |
| 元数据/索引manifest | 1.0.0选页 | 2.0.0全文document级目录＋页范围＋SQLite/embedding/hash；旧1.0.0并行支持 |
| 接口 | list/search/fetch | 三工具兼容，全文list只列33文档；新增read_evidence_page和view_evidence_page；参数均scalar |
| 检索 | 字面窗口 | 本地FTS5词法＋锁定版本的多语言E5向量、RRF；semantic不可用明确降级，不伪称混合 |
| 页面 | 选定文本物理行 | native/OCR分别标记、物理行、原页bbox/表格信息和按需真实图像；图像工具必须返回模型可见image block |
| 访问职责 | 已有各专科范围 | 原发肿瘤、药学、分子、放疗、神外、影像及独立审计共享访问；药学不包办病种策略或最终审计 |
| Agent上下文 | 部分页块工具结果 | Agent按任务检索/追读；不一次塞33篇PDF；质量/日期/异病种标记不会因全量登记消失 |
| 安全与恢复 | 原有policy/receipt/fingerprint | 新工具加入本地policy与引用回放，hash固定索引/解析/模型版本；禁止跨快照恢复；不开放任意host路径 |

## 边界和本轮交付

本轮交付共享完整库、真实本地混合检索、逐页/原图阅读、工具注册、Fat Skill说明、默认profile与真实依赖测试。临床语义由SA判断；Python只解析、索引、检索、定位、校验与记账。

本轮不宣称全部OCR和表格已临床认证；自动表格识别失败须保留原图和错误状态。剂量/单位/脚注冲突必须让SA回原页。经医生审阅的方案关系库与知识图谱属于后续版本，不以未经验证的自动摘要替代原文，也不将其留作本轮运行路径上的空实现。

本轮不混入KPS临床规则重写、全门控重构、其他药学规则/标签去重修复或模型变更；这些已记录独立问题，不能藉换库绕过。药品标签和患者检验缺失仍需原有工作流处理。

## 1. 解析与发布

- 新library skills/full_pdf_evidence，遵循develop-skill十门禁。读取既有corpus_manifest核对33个源PDF hash和实际618页；不改旧原件及26页快照。
- PyMuPDF读取native文本块与bbox；复用已存33页OCR，native与OCR分别保存。页记录包含物理PDF页、canonical全文行范围、抽取质量及可用表格/图像信息；原页可按需渲染。程序不以quality_status当作隐藏整篇文件的白名单。
- 原始文件与全部派生文件置workspace忽略目录。生成不可变manifest、SQLite页面/chunk/FTS索引、向量文件、模型及解析器版本/hash；构建临时目录成功后原子发布profile指针。拒绝覆盖同名不同内容快照。
- 文档标题/日期/类型复用已知资源元数据；未知日期不从文件名硬造。未知/截止后资料仍可见但明确标记，不作已满足知识时效的正面依据；旧固定manifest策略不变。

## 2. 本地多语言向量

采用intfloat/multilingual-e5-small作为首个可替换encoder，下载权重但不上传文献，固定模型revision与权重hash。单独workspace/.venvs环境和依赖锁，避免改MDT conda依赖。

构建/查询经固定worker子进程执行，不给Agent暴露shell。正文按模型tokenizer窗口切分（目标384 tokens、重叠48，含前缀预留），保留物理行映射；长表的检索片段不取代整页/原表读取。使用query:/passage:前缀与归一化向量。词法检索保留药物/基因字面，支持中文二字词及显式同义词；两路各取有界候选，以RRF融合并保留rank。

runtime禁止下载模型；失败显式semantic_unavailable并词法降级。manifest固定worker、解释器版本及模型文件hash，query cache以快照/查询为key。模型选择和参数需后续临床检索集消融，不声称本模型最优。

## 3. ACI与真实图像

- list_evidence_corpora：默认33文档，不列618页造成上下文膨胀；显示类型、日期、质量标记和总页数。
- search_evidence：选中文档或显式空corpus全库检索；返回原始片段、document/page/line/hash、检索模式、rank、降级信息；不按病种自动替SA选择文档。
- fetch_evidence_passage：保留100行上限和continuation，全文document的物理行稳定，旧选页ID仍走原路径。
- read_evidence_page(corpus_id,pdf_page)：返回该页完整来源范围及有界文本，含native/OCR、相邻页提示和表格定位；超长页提供行范围及fetch续读。
- view_evidence_page(corpus_id,pdf_page)：只渲染注册PDF的合法页，返回真实LangChain图像content block与无图像字节的溯源artifact；policy绑定时保留content_and_artifact。真实模型测试必须确认模型收到图像，不能只返回本地路径。
- 新页面工具纳入receipt和citation replay。原图不写入普通JSON日志回执，仅保存源hash/页/渲染hash与参数；回放验证物理来源不冒充临床正确。

## 4. SA分工

所有相关SA都能访问完整库，职责通过各自Skill明确：原发肿瘤判断策略/线次/适用人群，药学核对具体药物与实施前提，放疗和神外查局部治疗及围术期，分子核对分子证据，影像必要时查评价标准，独立审计检查来源是否支持结论。主席接受有来源的SA结论与缺口，不把全文库一次性复制到总报告提示。

各Skill补充分解问题、跨语言改写、无命中不能推出无证据、查整表/脚注、图像失败与OCR矛盾的修复路径，要求CitedClaim绑定实际读过的原文。获取全文不等于完成用药安全取证。

## 5. 开发与验收

1. 冻结本Plan与当前dirty源码基线，不拿HEAD冒充before，保留原有修改；记录版本manifest。
2. 依次完成library接口/边界/输入输出/工具契约，再写实现与针对性单测。
3. 真实依赖验证33/33文件、618/618页、逐页回源、篡改拒绝、跨profile隔离；验证中英检索和词法降级、图像ToolMessage、共享SA注册、旧snapshot回放。
4. 锁定来源与model，跑真实SA工具smoke（含原页图像）及Case16完整MDT，保存实际访问文档/页与最终claim链；网络失败和未通过门控如实记录，不用mock或绕门证明效果。
5. 跑现有广泛回归及十门禁validator；docs记录实际Test Evidence、局限、回滚命令和确切注册diff。
6. 本轮没有医生gold时，不报告临床Recall@k提升率。单独记录全页可访问、抽取质量、查询结果和临床质量四类状态。

## 官方API依据

https://pymupdf.readthedocs.io/en/latest/page.html
https://sbert.net/docs/package_reference/sentence_transformer/SentenceTransformer.html
https://huggingface.co/intfloat/multilingual-e5-small
https://docs.langchain.com/oss/python/langchain/tools
