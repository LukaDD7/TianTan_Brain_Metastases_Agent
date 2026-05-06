# 临床指南文档索引

本目录包含已解析的临床指南 PDF，用于 Agent 查询。

## 目录结构

```
sandbox/
├── GUIDELINES_INDEX.md          # 本文档 - 指南索引
└── Guidelines/                  # 已解析临床指南目录
    ├── NCCN_Clinical_Practice_Guidelines_in_Oncology_Central_Nervous_System_Cancers/
    │   ├── NCCN_Clinical_Practice_Guidelines_in_Oncology_Central_Nervous_System_Cancers.md
    │   ├── NCCN_Clinical_Practice_Guidelines_in_Oncology_Central_Nervous_System_Cancers_image_page_map.json
    │   └── images/
    ├── ASCO_SNO_ASTRO_Brain_Metastases/
    │   ├── ASCO_SNO_ASTRO_Brain_Metastases.md
    │   ├── ASCO_SNO_ASTRO_Brain_Metastases_image_page_map.json
    │   └── images/
    ├── EANOeESMO_Clinical_Practice_Guidelines_for_diagnosis_treatment_and_follow_up_of_patients_with_brain_metastasis_from_solid_tumours/
    │   ├── EANOeESMO_Clinical_Practice_Guidelines_..._brain_metastasis_from_solid_tumours.md
    │   ├── EANOeESMO_Clinical_Practice_Guidelines_..._brain_metastasis_from_solid_tumours_image_page_map.json
    │   └── images/
    ├── ESMO_Clinical_Practice_Guideline_for_the_diagnosis,_staging_and_treatment_of_patients_with_metastatic_breast_cancer/
    │   ├── ESMO_Clinical_Practice_Guideline_..._metastatic_breast_cancer.md
    │   ├── ESMO_Clinical_Practice_Guideline_..._metastatic_breast_cancer_image_page_map.json
    │   └── images/
    ├── Non-Oncogene-Addicted_Metastatic_Non-Small-Cell_Lung_Cancer_ESMO_Clinical_Practice_Guideline_/
    │   ├── Non-Oncogene-Addicted_Metastatic_Non-Small-Cell_Lung_Cancer_ESMO_Clinical_Practice_Guideline_.md
    │   ├── Non-Oncogene-Addicted_Metastatic_Non-Small-Cell_Lung_Cancer_ESMO_Clinical_Practice_Guideline__image_page_map.json
    │   └── images/
    ├── Oncogene-addicted_metastatic_non-small-cell_lung_cancer_ESMO_Clinical_Practice_Guideline_for_diagnosis,_treatment_and_follow-up/
    │   ├── Oncogene-addicted_metastatic_non-small-cell_lung_cancer_ESMO_Clinical_Practice_Guideline_for_diagnosis,_treatment_and_follow-up.md
    │   ├── Oncogene-addicted_metastatic_non-small-cell_lung_cancer_ESMO_Clinical_Practice_Guideline_for_diagnosis,_treatment_and_follow-up_image_page_map.json
    │   └── images/
    ├── Radiation_Therapy_for_Brain_Metastases/
    │   ├── Radiation_Therapy_for_Brain_Metastases.md
    │   ├── Radiation_Therapy_for_Brain_Metastases_image_page_map.json
    │   └── images/
    ├── Pediatric_cranial_stereotactic_radiosurgery_Meta-analysis_and_international_stereotactic_radiosurgery_society_practice_guidelines/
    │   ├── Pediatric_cranial_stereotactic_radiosurgery_Meta-analysis_and_international_stereotactic_radiosurgery_society_practice_guidelines.md
    │   ├── Pediatric_cranial_stereotactic_radiosurgery_Meta-analysis_and_international_stereotactic_radiosurgery_society_practice_guidelines_image_page_map.json
    │   └── images/
    └── congress_of_neurological_surgeons_systematic.2/
        ├── congress_of_neurological_surgeons_systematic.2.md
        ├── congress_of_neurological_surgeons_systematic.2_image_page_map.json
        └── images/
```

## 指南列表

| 指南名称 | 文件路径 | 用途 | 状态 |
|---------|---------|------|------|
| NCCN CNS Cancers | `Guidelines/NCCN_Clinical_Practice_Guidelines_in_Oncology_Central_Nervous_System_Cancers/` | NCCN中枢神经系统肿瘤指南 (2024版) | ✅ 已解析 |
| ASCO-SNO-ASTRO Brain Metastases | `Guidelines/ASCO_SNO_ASTRO_Brain_Metastases/` | ASCO-SNO-ASTRO脑转移瘤治疗指南 | ✅ 已解析 |
| EANO-ESMO Brain Metastases | `Guidelines/EANOeESMO_Clinical_Practice_Guidelines_for_diagnosis_treatment_and_follow_up_of_patients_with_brain_metastasis_from_solid_tumours/` | EANO-ESMO实体瘤脑转移诊断治疗指南 | ✅ 已解析 |
| ESMO Metastatic Breast Cancer | `Guidelines/ESMO_Clinical_Practice_Guideline_for_the_diagnosis,_staging_and_treatment_of_patients_with_metastatic_breast_cancer/` | ESMO转移性乳腺癌指南 | ✅ 已解析 |
| ESMO Non-Oncogene NSCLC | `Guidelines/Non-Oncogene-Addicted_Metastatic_Non-Small-Cell_Lung_Cancer_ESMO_Clinical_Practice_Guideline_/` | ESMO非驱动基因突变转移性NSCLC指南 | ✅ 已解析 |
| ESMO Oncogene-Addicted NSCLC | `Guidelines/Oncogene-addicted_metastatic_non-small-cell_lung_cancer_ESMO_Clinical_Practice_Guideline_for_diagnosis,_treatment_and_follow-up/` | ESMO驱动基因突变转移性NSCLC指南 | ✅ 已解析 |
| ASTRO Radiation Therapy BM | `Guidelines/Radiation_Therapy_for_Brain_Metastases/` | ASTRO脑转移放疗指南 | ✅ 已解析 |
| ISRS Pediatric SRS | `Guidelines/Pediatric_cranial_stereotactic_radiosurgery_Meta-analysis_and_international_stereotactic_radiosurgery_society_practice_guidelines/` | ISRS儿童颅脑立体定向放疗指南 | ✅ 已解析 |
| CNS Systematic Review | `Guidelines/congress_of_neurological_surgeons_systematic.2/` | 神经外科医师协会系统性综述 | ✅ 已解析 |

## 使用指南

### 查询流程

1. **全局文本搜索**: Agent 首先读取 `{guide_name}.md` 进行关键词匹配
2. **精确定位**: 使用 `{guide_name}_image_page_map.json` 获取图片所在页码
3. **视觉验证**: 调用 `render_pdf_page.py` 渲染特定页面进行人工确认

### 引用格式

引用指南时必须使用以下格式：
```
[Citation: {指南简称}, Page {页码}]
```

例如：
- `[Citation: NCCN_CNS, Page 23]`
- `[Citation: EANO-ESMO, Page 12]`
- `[Citation: ASCO-SNO-ASTRO, Page 8]`

### 快速参考

| 场景 | 推荐指南 |
|------|---------|
| 脑转移瘤整体管理 | NCCN_CNS, EANO-ESMO |
| 放疗方案选择 | ASCO-SNO-ASTRO, ASTRO_Radiation_Therapy |
| 乳腺癌脑转移 | ESMO_Breast_Cancer |
| NSCLC脑转移 | ESMO_Oncogene_NSCLC, ESMO_NonOncogene_NSCLC |
| 儿童患者 | ISRS_Pediatric_SRS |

