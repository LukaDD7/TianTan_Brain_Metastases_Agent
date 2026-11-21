# 实施结果：系统治疗Contract 1.0.0-rc.1

已完成工程实现，默认关闭V2。当前解决的是方案信息如何组织、取证、传递、检查和展示；尚不能宣布“化疗回答临床质量已提升”。应用release未变更，未提交或推送代码，原审计与旧MDT报告不回写。

## 改动和根因对应

1. **单药输出承载不了方案（RC-01/07）**：增加治疗史、当前处方组件/状态/日期、区室、完整选项、安全标准与患者实值、复评退出、适用性、行动缺口和覆盖审阅。剂量没有单位或出处被拒绝；未知保持未知。
2. **先靶点/PK挤压方案阅读（RC-02）**：新增V2专用主内科Fat Skill；先明确本次问题、读疾病方案，再扩展候选，按问题查询分子/临床CNS结局/PK及标签。保留V1 prompt便于比较。
3. **标签假成功（RC-03）**：按DailyMed官方SPL XML解析正文；空正文继续回退或明确metadata_only/partial/error；药物身份、途径、日期、所需章节与完整表格可见。标签回放失败不再用摘要标成verified。
4. **检索丢中文与表格条件（RC-04）**：保留中文/药名主体、别名和同义词，抑制重叠，100行fetch给continuation。医生库按10文档26个选页块显式注册，保留原PDF/文本hash和质量旗标。
5. **回放不等于适用（RC-05）**：物理、语义、患者适用三层记录；高影响声明全部语义审阅。Python只更新物理回放状态，不判断ALK→ROS1、IV→鞘内等外推是否临床可用。
6. **上游漏项透传（RC-06）**：7个决策槽位及具体gap送主席既有有界修订/仲裁；最新SA整份bundle成为最终系统方案来源，主席按source_option_ids排序。formatter只展示已有字段。

## 工程验证

最终结果和源码hash见[implementation_manifest.json](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/implementation_manifest.json)。完整回归包括AGENTS要求的graph、formatter、state、prognosis，以及node/SA/triage/检索/分子工具单元测试；新增合成fixture包含实际DeepAgent middleware集成，未用患者文本写单元测试。

两个既有测试因旧语义而更新：缺剂量章的标签不能再期待success；标签回放失败不能再期待摘要替代的verified。保留这些断言会保留已确认的缺陷，而不是验证修复。

医生库四项真实本地探针（肺癌培美、LM通路阻塞、TMZ、中文图卡）命中后按物理行重取，核对PDF页和hash。它们证明有限页块可检索/回放，不是临床金标准，也不是top-k泛化指标。人工/OCR关键数值仍需逐claim原图核验；初始库不含完整药品标签、胃/CRC/卵巢后线协议和全部支持治疗规范。

## 实际运行与未完成项

真实Case8 CLI已尝试，模型初始化报告缺少API key，未生成新MDT报告。批量执行器同样在凭据预检停下，回执为`blocked_missing_model_credentials`。本次没有填充假模型报告来冒充真实结果。

15例已准备为11重点＋4补充独立Case，保留输入hash、源码/Skill/schema指纹、固定manifest与截止日期、重复次数、医生0/1/2/N/A量表。模板尚待医生预注册必要决策、禁错和gold passages；当前case临床时点缺确认时为null。

以下仍待完成：可用模型凭据下的单SA/完整MDT；15例新报告及医生评审；预注册临床gold；使用独立冻结build与相同标签快照的A–D消融。当前执行器只实现D-doctor-only资源覆盖组，**不会把历史在线报告与新离线报告当资源增益实验**。未完成这些步骤前不改stable或默认启用范围。

## 使用

先建立资源manifest（原ZIP/PDF须已在本地审计目录）：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python scripts/build_doctor_evidence_manifest.py --dry-run
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python scripts/build_doctor_evidence_manifest.py
```

builder保存按内容hash命名的不可变manifest副本；run绑定副本，更新活动manifest不改旧run的来源。文本提取改变会得到新块ID。医生PDF、患者输入与trace均留在ignored workspace，不提交。

真实入口：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python core/v9_orchestrator_graph.py \
  -f patient_input/Set-1_field_packets/case_Case8_patient_605525_input.txt \
  --systemic-contract-v2 --evidence-policy doctor_collection_only \
  --evidence-manifest workspace/references/doctor_brain_metastasis_20261007/runtime_manifest.json \
  --knowledge-cutoff 2026-10-17 --db none \
  --trace-dir workspace/traces/systemic_contract_rc1/new_case8
```

批量先dry-run；选择新目录以保存既往清单：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python scripts/run_systemic_contract_eval.py \
  --output workspace/traces/systemic_contract_rc1/new_eval_plan
```

确认模型配置后使用相同参数加`--execute`（并换新目录），可加`--case Set-1:Case8`先运行一例。该执行器不提供临床自动评分；退出码0也不等于质量门全部通过。日志与report_metadata保留具体状态。
