# Chair 输入重复矩阵

## 1. 数据来源与计算口径

**VERIFIED：** 本矩阵直接来自冻结实验的 `revised_context.json`。B1 实际 Provider 请求中的 user message 与该 JSON 逐字一致；user message 14,005 字符，SHA-256 为 `c6024148cf69808a33b5128fbb3c8d5e5575486f6e9e3b8c6708ff2e8ed6f8c7`。System Prompt 为 1,656 字符，实际 Function Schema 为 9,330 字符且与 `revised_schema.json` 相同。

这里的“字符”是 `json.dumps(..., ensure_ascii=False, separators=(',', ':'))` 的序列化字符数，不是 Token。重复分为：

- **身份/引用重复：** 为绑定关系而出现，通常必要。
- **表示重复：** 同一对象在 compact view 与完整 view 中出现，需判断职责是否不同。
- **正文重复：** 同一临床事实被多次自然语言转述，或 excerpt 整段重复。
- **上游退化：** 无新增临床语义的收束、免责声明或空壳条目。

不得用字符减少单独证明重构成功；必须同时检查字段覆盖、来源和临床信息完整性。

## 2. 输入区域量化

| 区域 | 字符 | 占 user payload | 条目/特征 | 审计判断 |
|---|---:|---:|---|---|
| `patient_spans` | 651 | 4.6% | 8 个 P，每个原文一次 | 原始事实保留必要；不是主要重复来源 |
| `evidence` | 2,287 | 16.3% | 3 个 E；excerpt 有整段重叠 | 可去重窗口，但必须保留独立 locator 和实际读取边界 |
| `prepare_limitations` | 25 | 0.2% | 1 条 | 保留 |
| `synthesis_mode` | 13 | 0.1% | provisional | 保留，安全语义必要 |
| `missing_opinions` | 112 | 0.8% | 分子病理、神外 failed | 保留；与完整上游记录重复但成本低且安全价值高 |
| `upstream_opinions` | 10,085 | 72.0% | 6 个角色；4 个有 opinion，2 个失败 | 主要减负对象；含转述、details、空壳和退化文本 |
| `pharmacy_checks` | 121 | 0.9% | 2 个 compact checks | 与完整药学 checks 是表示重复；可绑定但不宜简单删除状态视图 |
| `pharmacy_targets` | 469 | 3.3% | 2 个实际用药目标 | 与药学药物记录部分重复；执行范围语义必要 |
| `upstream_isolated_items` | 2 | 0.0% | 空 | 保留结构 |

另有 `clinical_as_of` 与 `knowledge_cutoff` 各 12 字符。

## 3. 逐项重复矩阵

| 输入对象 | 出现位置 | 实测数量/形态 | 重复性质 | 临床或工程价值 | 建议责任方与处理 |
|---|---|---|---|---|---|
| 患者原始事实 P0001–P0008 | `patient_spans` | 8 条，每条一次 | 无原文多次复制 | 原始事实、日期、偏好和矛盾的锚点 | 上游/Runtime 保留唯一规范副本 |
| P 引用 | `upstream_opinions`、pharmacy targets | 上游共 77 次 P 引用，targets 另 2 次 | 合法关联，不等于正文重复 | 把专科判断绑定回原始事实 | Runtime 保留；不能为减字数删引用 |
| P0005 影像事实 | P 原文、Imaging findings/lesions、Radiation findings/plans、Primary episodes | P0005 在上游被引用 15 次，另有多次自然语言转述 | 高语义重复 | 病灶变化、对照和限制必须保留 | 上游生成去重视图；Chair 只接收相关专科独立判断，不重复整理事实 |
| P0004 既往照射 | P、Imaging、Radiation、Primary | 上游引用 10 次 | 高语义重复 | 既往实际治疗、缺野图和剂量是分决策关键 | 保留一次规范事实和各专科不同判断；去掉同义复述 |
| P0003/P0007 实际用药 | P、Primary、Pharmacy、targets | 各被引用 9/9 次，targets 各再引用 1 次 | 必要关联 + 正文重复 | 暴露不一致和实际用药不可丢 | Pharmacy 提供对账结论，Runtime 维护 targets，Chair 不重做药物提取 |
| E excerpt 段落 | E0001/E0002/E0003 | 7 段共 1,398 字符，仅 3 段唯一文本共 605 字符 | 整段正文重复 | 不同 read window 有独立溯源意义 | Evidence registry 可保留 locator；Chair view 使用去重段落并映射所有合法 E ID |
| Evidence title | 3 个 E | 同一标题 3 次 | 元数据重复 | 标识来源 | 小成本；可保留在规范 source registry |
| Imaging S002 statement | Imaging `patient_findings` | 1,286 字符 | 上游退化/免责声明堆积 | 前部含真实影像事实和限制；后部大量“结束/不重复”无新增信息 | 上游内容充分性与循环隔离；Chair 输入只保留完整临床语义，不截断关键限制 |
| Radiation S049/S055 | Radiation findings/details | S049 515 字符；S055 亦有大段收束 | 上游退化 | 前部事实仍必要 | 同上，不把整专科判为无效，只隔离退化片段 |
| Primary episodes | Primary `specialty_details.episodes` | 32 条；24 条仅 `source_id+p_refs`，30 条至多再含日期 | 空壳/低信息对象 | 有成分、疗效和实际暴露的少数 episode 必要 | Runtime/上游不将空壳加入 Chair 临床视图；规范存储仍可保留 |
| Specialist role/status | opinion 外层与 `opinion.role/execution_status` 内层 | 每科重复 | 表示重复 | 外层执行状态与内层模型声明可核对 | Runtime 生成单一权威状态，模型原文留在存储而非 Chair 主视图 |
| 缺失专科 | `missing_opinions` 与 `upstream_opinions` | 2 个角色各出现两处 | 小型状态重复 | 明确缺席，防止被当阴性意见 | 保留显式 missing list；完整记录可只用于审计 |
| Pharmacy checks | 完整 opinion 与 compact `pharmacy_checks` | S064/S065 的 target/status 再出现 | 有目的的表示重复 | 完整 assessment 与当前绑定状态分别有用 | Runtime 维护绑定；Chair 可读一个合并视图，避免两处状态冲突 |
| Pharmacy drug names/components | Pharmacy opinion 与 targets | Cloudsail/Paperfold 名称及成分重复 | 有目的的表示重复 | targets 定义实际核对范围 | 保留 target ID 与规范成分链接，正文只传药学对账结论 |
| S 引用 | `source_id` 和引用目标 | S001–S065 各分配一次 | 工程身份 | 让 Chair 选择具体上游判断而无需内部路径 | Runtime 分配；模型只处理允许的 S 引用 |

## 4. 不是“全文重复”的部分

**VERIFIED：** `interface.py:51-70` 将每份上游 handoff 序列化为一个 opinion，并没有在同一 payload 里再额外附加一份完全相同的“原始意见 + 精简意见”双副本。但一个 handoff 内同时含 `patient_findings` 与 `specialty_details`，下游专科又会转述同一 P，因此仍存在显著的语义重复。

同样，P/E/S 的多次出现多数是引用而非全文复制。优化目标应是“同一事实的临床语义只阅读一次，合法来源关系仍可追溯”，而不是机械删除所有重复 ID。

## 5. 输入重构后的覆盖检查

任何紧凑 Handoff 必须逐项证明保留：

| 信息 | 本例必须保留的内容 | 验证方式 |
|---|---|---|
| 影像变化及对照 | 2031-04-02 对比 2031-03-01；8→11 mm；右额叶新点；无灌注；未复核原始图像 | 字段级覆盖 + P 来源完整 |
| 既往实际治疗 | 2031-03-21 左顶叶照射；野图、剂量、分次未知 | 不与拟议 SRS/WBRT 混淆 |
| 实际药物暴露 | Cloudsail 自述与暂停矛盾；Paperfold 2031-04-03 实际使用 | Pharmacy handoff 与 target 绑定 |
| 疗效归属限制 | 胸部原发灶缩小，但暴露未核实，不能归因 | 保留不确定性，不被压缩成“有效” |
| 患者偏好 | 希望保留手部功能 | 独立字段或明确事实，不因短文本去重丢失 |
| 证据适用性 | 合成证据不提供诊断阈值、剂量或清除结论 | E locator 与限制均保留 |
| 专科独立判断 | Imaging 限制、Radiation plans、Pharmacy checks 等 | 不按正文相似度合并不同专科立场 |
| 专科缺席 | Molecular Pathology、Neurosurgery failed | Provisional 明示，Final Gate 继续阻断 |

## 6. 建议的最小输入结构

**PROPOSED：** 不新增 Agent，只在 Runtime 中生成 Chair 专用语义视图：

1. **Patient Context：** 规范 P 事实和关键时间关系，原始来源不变。
2. **Evidence Context：** 去重后的实际读取段落，保留每个 E 的合法 locator 映射。
3. **Specialty Handoffs：** 每科的独立 assessment/proposed actions/plans/checks、条件、风险和分歧；过滤空壳条目及已确认的无意义收束片段。
4. **Pharmacy Handoff：** 实际用药对账、安全问题、条件与 target 状态的一个合并视图。
5. **Missing / Incomplete：** 缺席专科、隔离项和未解决证据问题。

这只是视图重构，不允许上游替 Chair 决定总体 MDT 路径。新旧视图需做逐字段覆盖、引用完整性和人工临床对照；当前效果为 **NOT RUN**。
