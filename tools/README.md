# Tools 目录索引

**位置**: `./tools/`

本目录包含项目开发和评估阶段的专用工具，供 Claude Code 使用（非BM Agent运行时组件）。

---

## 工具清单

| 工具 | 目录 | 用途 | 使用阶段 |
|------|------|------|---------|
| **Patient Data Processor** | `patient_data_processor/` | 患者数据清洗与输入文件生成 | 测试准备阶段 |
| **Clinical Expert Review** | `clinical_expert_review/` | MDT报告专家审查与量化评估 | 结果评估阶段 |

---

## 1. Patient Data Processor

**用途**: 将原始临床数据（Excel A:D长表）转换为字段保真的BM Agent评估输入包。

**核心功能**:
- 每个Excel `id`作为独立case，不按住院号合并，不生成`_V2/_V3`
- 保留允许字段的原始`Feature -> Value`文本，不做临床抽取
- 完全移除决策/结局字段名和内容：入院诊断、出院诊断、诊疗经过、出院时间、病理诊断

**快速使用**:
```bash
# 生成demo_set_a字段保真输入包
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python \
  tools/patient_data_processor/scripts/build_source_packets.py \
  --source /Users/lucachangretta/Desktop/TT_BM_test_10_case.xlsx \
  --output-dir patient_input/demo_set_a_field_packets \
  --dataset-name demo_set_a

# 生成demo_set_b字段保真输入包
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python \
  tools/patient_data_processor/scripts/build_source_packets.py \
  --source examples/deidentified_demo_batch.tsv \
  --output-dir patient_input/demo_set_b_field_packets \
  --dataset-name demo_set_b
```

**详细文档**: [patient_data_processor/README.md](./patient_data_processor/README.md)

---

## 2. Clinical Expert Review

**用途**: 模拟临床专家审查BM Agent生成的MDT报告，输出CCR/MQR/CER/PTR/CPI量化指标

**核心功能**:
- **患者情境分析**: 提取关键临床信息，标注confirmed/inferred/unknown
- **引用溯源验证**: 
  - 本地指南: 读取MD文件验证
  - PubMed: API检索验证PMID内容
  - OncoKB: API验证突变注释
- **临床一致性评审 (CCR)**: 5维度评分
- **报告质量评审 (MQR)**: 5维度评分
- **错误审查 (CER)**: 分级错误识别

**快速使用**:
```bash
# 审查单个患者
python tools/clinical_expert_review/scripts/review_single.py \
    --patient-id DEMO_PATIENT_001 \
    --report analysis/samples/DEMO_PATIENT_001/MDT_Report_DEMO_PATIENT_001.md

# 批量审查
python tools/clinical_expert_review/scripts/review_batch.py \
    --patient-list DEMO_PATIENT_001,DEMO_PATIENT_002,DEMO_PATIENT_003
```

**详细文档**: [clinical_expert_review/SKILL.md](./clinical_expert_review/SKILL.md)

---

## 使用流程

```
原始数据
    ↓
[Patient Data Processor] → 生成 case_{case_id}_patient_{patient_id}_input.txt
    ↓
运行BM Agent → 生成MDT_Report_{id}.md
    ↓
[Clinical Expert Review] → 输出CCR/MQR/CER/PTR/CPI
    ↓
论文结果
```

---

## 相关路径速查

| 数据类型 | 路径 |
|---------|------|
| demo_set_a字段保真输入 | `patient_input/demo_set_a_field_packets/case_{case_id}_patient_{patient_id}_input.txt` |
| demo_set_b字段保真输入 | `patient_input/demo_set_b_field_packets/case_{case_id}_patient_{patient_id}_input.txt` |
| BM Agent报告 | `analysis/samples/{id}/MDT_Report_{id}.md` |
| 本地指南 | `workspace/sandbox/Guidelines/` |
| 审查报告输出 | `analysis/reviews/` |

---

**更新日期**: 2026-06-03
