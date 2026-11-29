# 完整PDF共享证据库：实施记录

2026-10-19。功能版本 `TTBM-FULL-CORPUS-RAG 1.0.0-rc.1`，工程迭代 `rc1.engineering.6`。编码前已冻结 [Plan与算法契约](PLAN.md)；本次没有修改临床contract或报告payload版本。

## 33篇如何分配

33篇全部登记在同一个共享库，按文档列目录，各SA按临床问题检索、追读原页。没有药学专属副本，也不将全部PDF一次装入提示词。

| 角色 | 使用全文库的责任 |
|---|---|
| 原发肿瘤SA | 病种、分子亚型、治疗线次、首选/备选策略及适用条件 |
| 药学SA | 具体药物、剂量前提、器官功能、相互作用、监测和联合/围术期风险；结合药品标签 |
| 分子SA | 分子证据、分型、试验及适用人群 |
| 放疗SA | SRS/WBRT、分割、与系统治疗配合及放射性坏死 |
| 神外SA | 手术适应证、围术期及与后续治疗衔接 |
| 影像SA | 必要时查评价标准和影像解释依据 |
| 独立审计SA | 复查来源是否支持实际结论、是否适用此病例；不能用检索到片段代替支持性判断 |

主席综合有来源的SA意见，处理冲突和缺口；共享可访问不代表每个病例必须读完33篇。

## 技术落地与版本diff

| 层面 | 实施前 | 本版 |
|---|---|---|
| 医生文献覆盖 | 10篇中的26个选页块 | 33篇、618页，2793个可检索chunk |
| 检索 | 文本窗口 | 本地FTS5＋多语言E5向量，RRF融合；语义编码失败明确降级词法检索 |
| 原页阅读 | 选页文本行 | 物理页/全文行、native与OCR分开标记、表格定位、按需真实页面图像 |
| 证据manifest | 1.0.0选页 | 增加2.0.0全文快照；旧版本同时支持 |
| 工具 | list/search/fetch | 原接口兼容，新增read_evidence_page/view_evidence_page |
| 默认CLI行为 | 旧目录/显式选页manifest | auto在安装全文库后选择doctor-full-v1；显式manifest优先；legacy可回退 |
| 回执 | 旧工具 | 新页面工具同样绑定policy、receipt、source/hash/page、citation replay |

索引使用锁定revision的 `intfloat/multilingual-e5-small`，384-token窗口、48-token重叠、query/passage前缀、归一化向量。模型运行于独立本地venv，runtime离线编码。未向embedding服务上传文献；选中的证据内容仍进入现有远程LLM上下文。

33页既有OCR已纳入；自动检测129个native表格，检测异常0页。这些是抽取计数，不是OCR/表格准确率。日期未知、超过截止日期、异病种、摘要级等标记保留给SA与审计判断；物理引用可回放不等于医学上有效。

页面图像在真实测试中曾出现ToolMessage-only识读错误。按[编码前补充说明](IMAGE_HANDOFF_CLARIFICATION.md)修复为带回执ToolMessage＋明确标注的证据图像附件；真实DeepAgent已读对同一原页表头。回执只保存来源/渲染hash，不存图像base64。

## 工程验收

- 完整回归：667 passed、2 skipped；跳过项为既有opt-in live测试。
- 新library单元测试13项、真实安装库集成测试3项均通过，覆盖618页回源、实际中英文向量检索、7角色工具注册、图像与旧快照回放。
- develop-skill Gate 1–10及Tripwire B全部通过。
- 真实DeepAgent图像测试：`gpt-6-luna-2026-09-22`正确读出ABC原PDF第4页的三列表头和期刊页眉。
- 新修改文件的git diff --check通过；新源码/交付文件未发现已配置密钥值。密钥文件权限600，文献、模型、索引和运行产物均处于忽略目录。
- 既有.gitignore会忽略所有test_*.py，本次仅增加新library测试目录的例外，确保新增单元/集成测试能随源码管理；没有改动运行时。

Case16完整MDT与实际来源使用情况见本记录末尾及implementation_manifest.json；工程测试通过不等于临床方案验收。

## 回滚、复现和源码边界

启动时显式传 `--evidence-profile legacy` 可回到此前默认目录；传 `--evidence-manifest <原固定manifest>` 可复现旧选页库。不同快照不能复用旧thread。构建和运行命令见 `skills/full_pdf_evidence/docs/full_pdf_evidence.md`。

实施前已有大量未提交改动。本次以冻结dirty源码作为before，差异见 [SOURCE_DIFF.patch](SOURCE_DIFF.patch)，每个文件的before来源和前后hash见 [diff_manifest.json](diff_manifest.json)。此前干净文件使用其HEAD内容；一个已dirty且未纳入初始冻结的输出契约文件明确标为按七项新增字段重建before，未冒充全仓HEAD基线。未提交或推送任何代码、密钥、文献或运行产物。

## 本版解决与未解决的问题

本版解决的是整库可访问、跨语言检索、原页核对和来源回放；同时通过各SA Skill规定查表/脚注、失败修复和证据绑定。它没有证明化疗回答的临床正确率已经提高。

仍需独立处理：药品标签取段/去重、相互作用API可靠性、SA查到证据后是否正确解读、方案/患者事实对齐、审计支持性判断。没有医生标注的检索题集与病例评分，本版不报告Recall提升或临床优越性。自动跨页表格重建、经医生验收的剂量/方案关系库也没有在本版实现。

## Case16真实运行结果

完整MDT进程退出码0，耗时811.3秒；运行前后固定的33个runtime来源hash一致。报告存在：True；completion_status：`research_report_saved_with_unresolved_gates`。

实际回执45条，完整性/运行绑定校验无效0条。5个角色/执行scope实际查询或展开新全文来源，共涉及3篇、检索/读取回执定位到26个不同物理页；不是读完33篇的声明。最终报告共12条claim引用，其中4条使用新全文库工具参数；Markdown残留临时REF：False。

Graph门控实际状态：`{"gate_1_passed": false, "gate_2_passed": null, "gate_3_passed": null, "inline_citation_audit_passed": true, "sa_revision_count": 2, "revision_count": 2, "failure_arbitration_count": 2}`。药学选项全部覆盖：True；源方案绑定一致：True。详细使用scope、工具和页号记录在版本manifest中；完整病例与运行回执只保留于workspace忽略目录。

本次暴露的药品标签回执取段/名称对齐、外部相互作用API失败及临床取证缺口没有因换库自动解决，临床质量验收仍为false。门控的null表示未形成通过结果，不能按通过解释；离线补跑规则检查也不能替代真实graph门。

最终Gate1指标为EGR **0.50**、SCR **0.75**；达到有限修复次数后保存研究报告，未进入Gate2/3。失败不应表述为“网络波动”：本次没有Azure连接/超时/限流异常，外部相互作用API另有2次失败。

### 观察到的原因和后续修复边界

1. **取到了文本，未绑定引用**：分子和放疗SA实际进行了全文检索，但对应结构化claim缺少tool_args_json及有效receipt ID；目录可见和搜索成功不能代替claim绑定。下一版应由执行器提供可选择的receipt/claim句柄，再按实际句柄确定性回填来源，禁止用模型自报verified替代执行回执。
2. **找到了相关文献，追读仍不足**：原发肿瘤SA展开的是指南前100行（首页/方法学），并明确未读取具体方案推荐；未将首页冒充治疗依据，但也没有完成治疗策略的正面取证。下一版需用临床问题级取证义务检验是否读到适用正文，未满足时定向补查或披露，不能强迫编造方案。
3. **主席剔除的来源被重新合并**：报告修订要求删除两条不可验证的正面指南声明；既有node_orchestrator_review在REF恢复后又调用_merge_report_citations，把上游SA引用补回，最终12条claim仍包含这两条。下一版需单独冻结“按实际使用REF回填、显式弃用来源不得复活”的contract，再修改并验证引用/门控链路；本次没有混入这项变更。
4. **药学工具与来源限制仍独立存在**：相互作用API失败、培美曲塞成功标签正文与可回读receipt不一致、卡瑞利珠单抗本地标签缺失。下一版需修复工具去重/回执交接及药名/制剂对齐，并保留本地标签不可得的真实状态；普通指南全文不能替代适用制剂说明书。

这些结论来自本次真实trace和现有代码，不是对33篇PDF内容质量的统计结论。完整库已接入，但此病例没有证明化疗/药学表现已达到临床可放行标准。
