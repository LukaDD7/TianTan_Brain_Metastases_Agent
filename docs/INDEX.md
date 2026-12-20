# TianTan Brain Metastases MDT Agent — 文档总索引（Docs Index）

> 最后更新：2026-12-20（分支：`v10.2-audit-memory-evolution`）  
> 所有患者原始数据与去标识化病例均严格存放于 `.gitignore` 保护的本地 `private/` 目录，本索引仅包含方法学、工程协议与聚合统计文档。

---

## 一、V10.3 核心研究与实验文档（当前主线）

| 文档 | 核心内容 | 适用对象 |
| :--- | :--- | :--- |
| [`v10.3_research_master_protocol.md`](./v10.3_research_master_protocol.md) | **顶刊四支柱研究总方案**：科学立意、Phase A/B 队列蓝图、6 大脑转移临床安全桶、6 臂盲法对照（含静态专家清单基线）、AI-人类审计校准与多中心交叉 Reader Study | 全体研究者 / 论文写作 / 临床合作PI |
| [`v10.3_cohort_remediation_and_clinical_safety_domains.md`](./v10.3_cohort_remediation_and_clinical_safety_domains.md) | **数据层防泄漏重构与队列封签记录**：6 项重大数据隐患修复、353 例全量清洗池验收表、N=276 四分集正式队列（`DEV 60 / VAL 40 / TEST_HELD_OUT 99 / TEST_TEMPORAL 77`）及 6 桶代码改动清单 | 数据工程 / 审稿人方法学核查 |
| [`v10.3_dev_experiment_launch_checklist.md`](./v10.3_dev_experiment_launch_checklist.md) | **隔壁开发线实验启动清单**：手术偏态队列下的 Phase A / Phase B 两阶段零返工实验组织法、冻结证据时间边界规约、DEV/VAL 基线与 Round 1–2 启动命令 | 开发线 / 实验执行 |
| [`v10.3_temporal_drift_experiment_draft.md`](./v10.3_temporal_drift_experiment_draft.md) | **`TEST_TEMPORAL`（2024–2025，N=77）抗指南/药物漂移机制实验初版**：基于本院 276 例实测跨时代新药/场景漂移统计、4 项核心定量指标与待临床审核确认清单 | 肿瘤内科 / 放疗科医师审核 |
| [`v10.3_expert_checklist_and_reader_study_sop.md`](./v10.3_expert_checklist_and_reader_study_sop.md) | **临床资源执行包**：Part A 人类专家静态核查清单基线（Arm 4，12 条待盲态签字）；Part B 6 大安全桶严重度分级量表、AI-人类校准与多中心随机交叉 Reader Study SOP | 神外 / 放疗 / 肿瘤内科高年资医师 |

---

## 二、安全不变量与历史基线文档

| 文档 / 目录 | 说明 |
| :--- | :--- |
| [`SAFETY_INVARIANT_SCOPING.md`](./SAFETY_INVARIANT_SCOPING.md) | 安全不变量边界与高危声明校验规范 |
| [`dose_source_analysis.md`](./dose_source_analysis.md) | 剂量与参数来源核验分析 |
| [`v10/`](./v10) · [`v10.1/`](./v10.1) · [`v9/`](./v9) | 历史版本架构与实现回执（归档参考） |

---

## 三、核心代码与脚本快速入口

- **队列防泄漏清洗**：`scripts/bm_cohort_infra/ingest_cohort.py`
- **V10.3 四分集锁定封签**：`scripts/bm_cohort_infra/build_v10_3_formal_cohort.py`
- **6 大脑转移临床安全桶模型与线协议**：`mdt_v10_multi/models.py`、`mdt_v10_multi/fields.py`
- **审计与盲审提示词**：`mdt_v10_multi/prompts/evidence_auditor.md`、`mdt_v10_multi/prompts/blind_audit.md`
- **程序性记忆与受控自进化引擎**：`mdt_v10_multi/memory/`（`schema.py`、`cohort.py`、`injector.py`、`guardrails.py`、`evolution.py`、`receipts.py`、`experiment_runner.py`）
- **核心单元测试**：`mdt_v10_multi/tests/test_clinical_safety_domains.py`、`mdt_v10_multi/tests/test_memory*.py`
