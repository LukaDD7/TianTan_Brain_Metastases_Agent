# 实际Version Diff：baseline → 1.0.0-rc.1

日期：2026-10-17。Before为`1f2edc572f272ecdd51826dc3b59577f08080b4b`，After为当前未提交工作区；不虚构实现commit。原draft审阅文件保持不变。

| 对象 | Before | 本次实际After |
|---|---|---|
| 行为契约 | 未声明 | `TTBM-SYSTEMIC-THERAPY 1.0.0-rc.1`；工程候选，临床验收待办 |
| SA/最终payload | legacy模型 | 保留V1；新增显式`2.0.0`模型/reader及开关，未知版本拒绝；V1模型直接读V2也拒绝 |
| CNS暴露 | 四值必填 | V2证据状态与分类分离；未知为null，不能映射none；旧字段V2固定null |
| 标签结果 | metadata可假success | `2.0.0`；SPL XML正文、章节覆盖/缺项、产品/途径、hash/日期、实际回退；没有正文不成功 |
| provenance | path/line/tier | 增加`2.0.0`hash/PDF页/块/质量/版本/日期；无历史来源不编hash |
| 医生manifest | 暂存，不在runtime目录中 | `1.0.0`，10文档26选页块；需显式传manifest；全集33PDF/618页未整体注册 |
| run模式 | 无本次模式 | standard/offline_fixed/doctor_collection_only；工具执行器、内置工具middleware、citation replay均约束 |
| 应用release | AGENTS声明beta.3 | 不变；未默认启用V2 |

| 原Diff ID | 实施状态及落点 | 验证边界 |
|---|---|---|
| VD-01/02 | V2专用Fat Skill替换旧prompt；方案指南先行、有来源候选扩展、按需PK/OncoKB | prompt接线通过；真实Agent行为待模型运行 |
| VD-03/04 | 标签正文XML解析，7类章节、无1600字符静默截断、途径/产品及组合歧义拒绝；请求章节不足为partial | XML/空正文/长表/回退/错产品或途径/全源错误fixture通过；组合仍需人工确认，不作自动产品等价映射 |
| VD-05/06 | Unicode与中英药名主体、双语同义词、重叠窗口抑制；fetch仍最多100行并明确continuation | 词法检索，不声称embedding/语义重排；跨页表需Agent逐块读取 |
| VD-07 | 三层状态；auditor取消对高影响声明的语义抽检豁免；物理结果可复用 | schema/流程已接；人群/途径是否适用仍由Agent判断，未声称临床错配检出率 |
| VD-08/14 | 时间轴、当前组件状态/日期/病历出处；规则与实值分开；可执行gap与7槽位 | 不填患者缺值；数值剂量需dose_basis、单位和出处；历史值不是当前值 |
| VD-09 | 覆盖缺口送主席既有修订/仲裁；具体问题含责任、补齐前限制与分支 | 无新全局证据停机门；真实多轮修订待病例验证 |
| VD-10/11 | 稳定文档/页/文本hash块ID；manifest不可变副本及原PDF；质量旗标可回放 | 未把OCR整页核验等同每个剂量数值认证；误入、摘要、未确认版本未进入初始26块 |
| VD-12 | ContextVar按run隔离并绑定worker；离线拒绝外网及内置shell/文件/委派绕行；doctor-only拒绝旧库/外部标签 | 实际DeepAgent假模型集成验证了内置execute阻断与结构化输出可完成；模型服务通信不算证据联网 |
| VD-13/15 | V2独立模型；最新SA bundle深拷贝，source_sa_output_id/revision和source_option_ids；claim_id不被同源去重丢失 | 结构/来源/版本引用fixture通过；主席新增药/阈值仍需SA修订，普通警示不冒充临床裁决 |
| VD-16 | 工程回归、真实库检索回放、15例清单/医生量表与运行回执分别保存 | 未完成15例新报告、医生盲评或A–D消融；不能声称临床提升 |

额外必要接线：模型初始化改为执行时加载，`get_sa_config(...,resolve_model=True)`供runtime使用，检查工具/schema不需要API key。标签和检索的真实缺陷修复适用于旧执行路径；关闭V2只回退决策payload/prompt，不会恢复空标签假成功。完整旧版本回退需固定baseline代码、Skill、manifest和reader组合。

数据形状以Python schema为准：`current_regimen.components[]`；历史/拟议剂量分别用`dose_basis=patient_record/proposed_standard`明确来源；bundle的`evidence_ids`只指向SA稳定claim_id，正文仍用既有REF回填。源图定位当前采用PDF物理页，未实现表格单元bbox或自动视觉数值认证。

证据日期边界：显式knowledge_cutoff时，未固定且无日期的旧自动发现库不作正证据；manifest未知日期不放行，只有年份/月时按该期末日保守比较。standard中标签日期未知/晚于截止返回error/gap。临床时点未知保留null，不从生成日期推断。
