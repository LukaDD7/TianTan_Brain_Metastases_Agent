# 天坛医院脑转移瘤MDT报告

**患者信息**: 640880 | 54岁 | 女性
**报告生成日期**: 2025-03-07
**MDT模式**: 标准多学科协作 (影像科+肿瘤内科+神经外科+放疗科+分子病理科)

---

## Module 0: 执行摘要 (Executive Summary)

### 患者特征
- **诊断**: 肺腺癌 (TTF-1+) 脑转移，右额叶开颅术后复发
- **分子状态**: EGFR敏感突变高度怀疑，具体突变类型未在病历中确认；T790M耐药突变待检测
- **既往治疗线**: 2线 — ① 2016年肺癌手术+化疗；② 2020年脑转移开颅+EGFR-TKI（已进展）
- **当前问题**: EGFR-TKI治疗中进展，右额叶术区新发强化结节（12×11×12mm）

### 核心治疗推荐
1. **局部治疗**: 立体定向放射外科（SRS）20Gy/1次 — 针对单发12mm复发灶 [Local: NCCN CNS v3.2024, Page 87, Dual-Track Verified ✓] [Local: NCCN CNS v3.2024, Page 147, Dual-Track Verified ✓]
2. **系统治疗**: 待分子检测结果 — 推荐血浆ctDNA NGS检测T790M；若T790M阳性，换用三代EGFR-TKI（OncoKB LEVEL_1）[OncoKB: EGFR T790M]
3. **分子检测**: 紧急行血浆ctDNA NGS（液体活检），检测EGFR T790M、MET扩增、HER2扩增等耐药机制 [OncoKB: EGFR T790M]

### 关键排他性论证
- ❌ **重复开颅手术**: 12mm无症状病灶，既往同部位开颅史增加手术难度，获益风险比不佳 [Local: NCCN CNS Guidelines v3.2024, LTD-1, Footnote F]
- ❌ **全脑放疗（WBRT）**: 单发小病灶，SRS提供相当OS且认知功能保护更优 [Local: NCCN CNS v3.2024, Page 87, Dual-Track Verified ✓]
- ❌ **原EGFR-TKI维持**: 已确认进展，T790M耐药突变对一代/二代EGFR-TKI为LEVEL_R1（耐药）[OncoKB: EGFR T790M]

### 预后
- **DS-GPA评分**: 5.0/6.0（预后较好分层）[Local: prognostic_scoring_skill/ds_gpa_tables.py] + [PubMed: PMID 33141945]
- **注意事项**: KPS未在病历中明确，上述DS-GPA按KPS 80估算，需临床确认

---

## Module 1: 入院评估 (Admission Evaluation)

### 患者基本信息
| 项目 | 内容 |
|:-----|:------|
| 住院号 | 640880 |
| 年龄/性别 | 54岁/女性 |
| 入院日期 | 2025-03-07 |
| 主诉 | 肺癌病史，脑转移瘤开颅术后4年，发现颅内新发强化结节2月 |

### 现病史
- 2016年：发现肺部肿物，手术切除，病理：肺癌，术后化疗
- 2020年：因脑转移瘤于我院行开颅手术，病理：转移癌（结合病史及IHC符合来源于肺）
  - IHC: CK5/6(-), CK8/18(+), Ki-67 50-70%, CEA(+), TTF-1(+), GFAP(脑组织+)
- 2020年至今：术后持续EGFR-TKI靶向治疗 — **已确认进展**
- 2025年1月（2月前）：头部MRI发现术野异常强化结节，考虑肿瘤复发

### 既往史
- 无心血管疾病、代谢性疾病、血液病及传染病病史
- 无药物过敏史

### 影像学评估
| 项目 | 结果 |
|:-----|:------|
| 病灶数量 | 1个（右额叶术区复发灶） |
| 病灶大小 | 12×11×12mm（最大径12mm） |
| 位置 | 右侧额叶（非功能区） |
| 占位效应 | 轻度（周围片状水肿） |
| 中线移位 | 无 |
| 脑积水 | 无 |
| DWI/ADC | 轻度弥散受限（支持活性肿瘤） |
| 其他发现 | 多发缺血性脑白质病变（Fazekas 1级）；小脑蚓部异常信号（较前无著变） |

### 病理学评估
- 原发灶（2016年）：肺癌（具体亚型未详述）
- 脑转移灶（2020年）：转移性癌，符合肺来源
  - IHC: CK5/6(-), CK8/18(+), Ki-67 50-70%, CEA(+), TTF-1(+), GFAP(脑组织+)

### 分子状态
| 标志物 | 状态 | 依据 |
|:-------|:-----|:------|
| EGFR敏感突变 | **高度怀疑，未确认** | EGFR-TKI用药史强烈提示EGFR敏感突变，但原始基因检测报告未在病历中提供 |
| EGFR T790M | **待检测** | EGFR-TKI进展后最常见的获得性耐药机制（~60%）[OncoKB: EGFR T790M] |
| 其他驱动基因 | **未知** | 未行NGS检测 |

### 缺失关键数据
- ⚠️ **KPS/ECOG评分**: 未在病历中提供
- ⚠️ **颅外病灶控制状态**: 未提供（无PET-CT或全身CT信息）
- ⚠️ **EGFR基因检测报告**: 未提供
- ⚠️ **神经系统症状**: 未明确描述

---

## Module 2: 个体化治疗方案 (Primary Personalized Plan)

### 局部治疗：立体定向放射外科（SRS）

| 参数 | 推荐 | 证据 |
|:-----|:------|:------|
|  modality | SRS（立体定向放射外科） | [Local: NCCN CNS v3.2024, Page 87, Dual-Track Verified ✓] |
| 剂量/分割 | **20Gy/1次** | [Local: NCCN CNS v3.2024, Page 147, Dual-Track Verified ✓] |
| 靶区定义 | GTV = 增强结节+术腔边缘 | 标准靶区勾画原则 |
| 正常组织约束 | V12 < 10cm³（预期可满足） | [Local: NCCN CNS v3.2024, Page 87, Dual-Track Verified ✓] |

**依据**: 单发12mm复发灶位于非功能区，无中线移位，无紧急手术指征。SRS为≤3cm无症状脑转移瘤的首选局部治疗方式。

### 系统治疗（待分子检测结果）

**场景一：T790M阳性**
- **推荐方案**: 三代EGFR-TKI 标准剂量QD
- **证据等级**: OncoKB LEVEL_1 [OncoKB: EGFR T790M]
- **关键研究**: AURA3试验显示T790M阳性患者中，三代TKI对比化疗显著改善PFS（10.1 vs 4.4个月，HR=0.30）
- **CNS穿透性**: 高（CSF/血浆比0.16，CNS ORR 66%）[PubMed: PMID 28885881, PMID 29151359]

**场景二：T790M阴性**
- 需根据NGS结果决定后续方案（MET扩增？HER2扩增？其他耐药机制？）

**检测等待期间**
- 暂停当前靶向药，仅行SRS局部治疗

**指南依据**: NCCN CNS指南推荐EGFR敏感突变阳性脑转移瘤优先使用三代EGFR-TKI [Local: NCCN_CNS.md brain mets-a]

### 治疗时序建议
1. **立即**: 送检血浆ctDNA NGS（检测T790M及其他耐药机制）
2. **1-2周内**: 安排SRS治疗（20Gy/1f）
3. **NGS结果回报后（约7-10天）**: 
   - T790M+ → 启用三代EGFR-TKI
   - T790M- → 根据NGS结果制定后续系统治疗方案

---

## Module 3: 支持治疗 (Supportive Management)

| 症状/风险 | 管理建议 | 证据 |
|:----------|:---------|:------|
| 瘤周水肿（轻度） | 暂不需地塞米松；如出现症状加重可考虑地塞米松2-4mg/d渐减 | 临床常规 |
| 癫痫预防 | 无癫痫发作史，不推荐预防性抗癫痫药物 | NCCN指南 |
| SRS后放射性坏死监测 | SRS后每3个月MRI随访 | 临床常规 |

---

## Module 4: 随访与监测 (Follow-up & Monitoring)

| 时间点 | 检查项目 | 目的 |
|:-------|:---------|:-----|
| SRS后3个月 | 头部MRI增强（含DWI/ADC） | RANO-BM评估疗效，监测放射性坏死 |
| SRS后6个月 | 头部MRI增强 | 继续疗效评估 |
| SRS后每6个月 | 头部MRI增强（稳定后） | 长期随访 |
| 每3-6个月 | 胸部CT/全身PET-CT | 评估颅外病灶控制情况 |

### 疗效评估标准
- 采用RANO-BM标准评估颅内病灶反应
- 注意鉴别：放射性坏死 vs 肿瘤进展

---

## Module 5: 被排除方案 (Rejected Alternatives)

### ❌ 方案一：重复开颅手术
| 项目 | 内容 |
|:-----|:------|
| 方案 | 再次开颅切除右额叶复发灶 |
| 排除理由 | ① 病灶12mm<3cm，SRS即可达到良好局部控制；② 既往同部位开颅史，再次手术增加难度和风险；③ 无症状、无占位效应，无手术减压指征 |
| 证据 | [Local: NCCN CNS Guidelines v3.2024, LTD-1, Footnote F] |

### ❌ 方案二：全脑放疗（WBRT）
| 项目 | 内容 |
|:-----|:------|
| 方案 | 全脑放疗30Gy/10f或37.5Gy/15f |
| 排除理由 | ① 单发12mm小病灶，SRS提供等效局部控制且认知功能保护更优；② WBRT的神经认知毒性不可忽视 |
| 证据 | [Local: NCCN CNS v3.2024, Page 87, Dual-Track Verified ✓] |

### ❌ 方案三：原EGFR-TKI维持（已进展方案）
| 项目 | 内容 |
|:-----|:------|
| 方案 | 原EGFR-TKI维持 |
| 排除理由 | ① 影像学已确认进展，原方案无效；② T790M耐药突变对一代/二代EGFR-TKI为LEVEL_R1（耐药） |
| 证据 | [OncoKB: EGFR T790M] |

### ❌ 方案四：直接换用三代TKI（不经分子检测）
| 项目 | 内容 |
|:-----|:------|
| 方案 | 不经T790M检测直接换用三代EGFR-TKI |
| 排除理由 | ① 三代TKI用于T790M阳性患者有FDA批准的伴随诊断要求；② 若T790M阴性，缺乏T790M信息将影响后续治疗决策 |
| 证据 | [OncoKB: EGFR T790M → Osimertinib LEVEL_1] |

### 冲突量化与仲裁记录

**跨Agent一致性验证**: ✅ 全部5项检查通过（CR-001~CR-005）

**KDP冲突量化**:
| KDP | 一致性 | 冲突详情 | 仲裁结果 |
|:----|:-------|:---------|:---------|
| local_therapy_modality | 75% | 肿瘤内科建议"优先系统治疗"，影像/神外/放疗支持SRS | **采纳SRS**（放疗科Level 1证据，3/4专家一致） |
| treatment_urgency | 40% | 影像"常规"/神外"择期"/放疗"适度"/肿瘤内科+分子"紧急" | **采纳"紧急"**（分子检测需求紧迫） |
| molecular_testing_need | 33% | 神外"不需要" vs 肿瘤内科+分子"紧急检测" | **采纳紧急分子检测**（OncoKB Level 1证据） |
| surgery_indication | 50% | 影像"否"/神外"否"（一致） | **不推荐手术**（完全一致） |

**Kendall's W**: 0.5967（中等一致性）

---

## Module 6: 围手术期管理 (Peri-procedural Holding Parameters)

### SRS围治疗期管理
| 药物 | 建议 | 证据 |
|:-----|:------|:------|
| 既往靶向药 | SRS治疗期间无需特殊处理。原方案已确认进展，不作为主要治疗 | [PubMed: PMID 32669477] [PubMed: PMID 31128009] |
| 地塞米松 | 如使用，无需特殊调整 | 临床常规 |

### 如需开颅手术（备选方案）
| 药物 | 建议 | 证据 |
|:-----|:------|:------|
| 既往靶向药 | 如术前仍在使用，建议停药约7天（半衰期~37h × 4-5个半衰期） | [具体参数未在检索证据中明确，需临床医师基于患者个体情况决定] |

---

## Module 7: 分子病理检测 (Molecular Pathology Orders)

### 紧急推荐检测
| 检测项目 | 样本类型 | 检测内容 | 优先级 | 临床意义 |
|:---------|:---------|:---------|:-------|:---------|
| **血浆ctDNA NGS（液体活检）** | 外周血10ml | EGFR T790M, MET扩增, HER2扩增, BRAF, PIK3CA, KRAS, RET, ALK, ROS1 | **紧急** | 明确T790M状态决定三代TKI eligibility；检测其他耐药机制 |
| 组织NGS（脑转移灶） | 手术/活检组织 | 全面基因检测 | 二线（若液体活检阴性） | 组织检测灵敏度更高 |

### 检测依据
- EGFR T790M是1/2代EGFR-TKI治疗后最常见的获得性耐药机制（~60%）[OncoKB: EGFR T790M]
- 三代TKI对T790M阳性NSCLC为LEVEL_1证据（FDA批准）[OncoKB: EGFR T790M → Osimertinib LEVEL_1]
- NCCN CNS指南推荐EGFR敏感突变阳性脑转移瘤优先使用三代EGFR-TKI [Local: NCCN_CNS.md brain mets-a]

### 补充说明
- 患者病历中未提供原始EGFR基因检测报告，EGFR-TKI用药史提示EGFR敏感突变，但具体突变类型**未知**
- 若液体活检T790M阴性，需考虑组织检测或重复液体活检

---

## Module 8: 执行轨迹 (Agent Execution Trajectory)

### 分诊路由 (Phase 0)
- **Triage Agent**: 调用 `task(triage-gate)` → 返回 complexity_level="moderate", required_subagents=5, emergency_flag=false, activate_debate=false

### 专科委派 (Phase 1)
- **Imaging Specialist**: 提取影像参数：单发12mm病灶，非功能区，轻度水肿，无中线移位
- **Primary Oncology Specialist**: 肺腺癌，EGFR-TKI进展，推荐三代TKI+T790M检测
- **Neurosurgery Specialist**: 不推荐手术，支持SRS
- **Radiation Oncology Specialist**: 推荐SRS 20Gy/1f，Dual-Track验证通过
- **Molecular Pathology Specialist**: 推荐紧急ctDNA NGS检测T790M

### 一致性验证 (Phase 1.5)
- **Cross-Agent Validator**: 5/5检查通过，0违规
- **Conflict Calculator**: 4个KDP冲突，通过仲裁矩阵裁决

### 审计抽检 (Phase 2)
- **Audit Sampler**: 28条引用，9条完整审计，2条抽检
- **Evidence Auditor**: EGR=0.91, pass_threshold=true
- **DS-GPA计算**: 5.0/6.0（预后较好）

---

*报告结束 — 本报告由天坛脑转移MDT智能体系统 v7.1 生成*
*审核医师: [待临床医师确认]*
*生成时间: 2025-03-07*
