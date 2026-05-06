# TODO — 可信溯源体系升级 (v8.2)

> **目标**: 将 CitedClaim 从"扁平引用容器"升级为"自描述的可验证声明"，
> 实现验证责任前移到 SubAgent，Auditor 从全量审计变为分级抽查。
> **对标**: FUTURE-AI (BMJ 2025) Traceability 原则 + CiteGuard (NeurIPS 2025) 两阶段过滤 + TripleCheck (ACL 2025) 粒度化验证

---

## Phase 1: 核心 Schema 升级 + SA 前置验证 (R0 前必须完成)

### P1.1 CitedClaim Schema 升级
- **文件**: `schemas/v6_expert_schemas.py`
- **变更**:
  - 新增 `claim_type` 字段 (9 种声明类型枚举)
  - 新增 `citation_type` 字段 (oncokb / pubmed / local_guideline / vlm_visual)
  - 新增 `verification_method` 字段 (7 种验证方法枚举)
  - 新增 `verification_evidence` 字段 (验证的具体证据文本)
  - 新增 `source_agent` 字段 (来源 SA 标识)
- **状态**: ✅ 已完成 (2026-05-04)

### P1.2 SA 前置验证协议
- **文件**: 所有 SA prompt 文件 (5 个)
- **变更**: 每个 SA prompt 新增"引用自证协议"段落，要求生成 CitedClaim 后必须自行验证并填 verification_method/evidence
- **涉及文件**:
  - `agents/imaging_prompt.py`
  - `agents/primary_oncology_prompt.py`
  - `agents/neurosurgery_prompt.py`
  - `agents/radiation_prompt.py`
  - `agents/molecular_pathology_prompt.py`
- **状态**: ✅ 已完成 (2026-05-04)

### P1.3 代码级抽检机制
- **文件**: `agents/orchestrator_prompt.py` + 新增 `tools/audit_sampler.py`
- **变更**: 用 Python `random.sample()` 从 verified=true 的引用中预选具体条目，写入 Auditor 任务描述，替代纯 prompt 指令
- **状态**: ✅ 已完成 (2026-05-04)

---

## Phase 2: 验证路由 + 后处理拦截 (R0-R1 之间)

### P2.1 验证路由引擎
- **新增文件**: `core/claim_verifier.py`
- **功能**: 根据 claim_type 路由到对应验证器
  - `_verify_gene_drug()` — gene_drug_response
  - `_verify_dose()` — dose_regimen (纯代码，比对安全不变量)
  - `_verify_surgical()` — surgical_indication (grep 指南)
  - `_verify_radiation()` — radiation_modality (grep 指南 + 剂量表)
  - `_verify_guideline()` — guideline_recommendation (grep 本地指南)
  - `_verify_meta()` — meta_analysis_finding (PMID + 摘要匹配)
  - `_verify_epi()` — epidemiology_data (PMID 摘要匹配)
  - `_verify_safety()` — safety_contraindication (纯代码，映射安全不变量)
  - `_verify_formula()` — prognostic_score (纯代码，公式重算)
- **状态**: ✅ 已完成 (2026-05-04)

### P2.2 submit_mdt_report 代码级引用验证
- **文件**: `interactive_main.py`
- **变更**: Gate 1.5 新增代码级引用验证 — 扫描 SA 输出 JSON，调用 `core/claim_verifier.verify_batch()`，高风险 claim (dose_regimen/safety_contraindication/gene_drug_response) 验证失败 → 阻止提交
- **状态**: ✅ 已完成 (2026-05-04)

### P2.3 Failure Mode Taxonomy
- **新增文件**: `schemas/failure_mode_schema.py`
- **功能**: 每个 Case 自动记录失败类型 (hallucination / wrong_ebm / unsupported / safety_violation / ...)
- **状态**: ✅ 已完成 (2026-05-04)

---

## Phase 3: 高级特性 (R1-R2 之间)

### P3.1 Embedding 相似度验证
- **文件**: `core/claim_verifier.py`
- **功能**: `verify_embedding_similarity()` — 字符 n-gram 余弦相似度 (阈值 0.3)，用于 meta_analysis_finding / epidemiology_data 的 Tier 2 验证。生产环境可替换为 text-embedding-3-small API。
- **状态**: ✅ 已完成 (2026-05-04)

### P3.2 跨 Agent 错误传播追踪
- **文件**: `schemas/v6_expert_schemas.py` + `core/claim_verifier.py`
- **功能**: CitedClaim 新增 `propagation_path: List[str]` 字段 + `analyze_propagation()` 函数检测传播链、方法冲突、孤立引用
- **状态**: ✅ 已完成 (2026-05-04)

### P3.3 低 confidence 自动升级审计
- **文件**: `tools/audit_sampler.py`
- **功能**: `LOW_CONFIDENCE_THRESHOLD = 0.5`，confidence < 0.5 的 claim 自动升级为 full_audit（即使 verified=true）
- **状态**: ✅ 已完成 (2026-05-04)

---

## Phase 4: SubAgent 执行透明化 (待实现)

> **问题**: deepagents 框架中 SubAgent 完全在远程执行（类似 Claude Code 后台模式），中间过程（LLM 推理 token、工具调用 stdout）不传回 orchestrator。导致：
> - 只能看到最终 JSON result，看不到 SA 内部工具调用过程
> - SA 卡住时无法判断是在等 API 响应还是死循环
> - `Ctrl+C` 无法修复，只能 kill 整个进程

### P4.1 心跳日志机制
- **文件**: `interactive_main.py`
- **功能**: 在 orchestrator 轮询 `check_async_task` 期间，每隔 5 秒打印一行 `"等待 {SA_name}... ({n}s)"`，让你知道没卡死
- **状态**: ⏳ 待实现

### P4.2 实时执行日志追加通知
- **文件**: `interactive_main.py`
- **功能**: 每次工具调用执行完毕，在终端打印 `"📝 执行日志已追加 (共 N 条)"`，让你知道执行日志在增长
- **状态**: ⏳ 待实现

### P4.3 SA 内部工具调用过程捕获（高级）
- **文件**: `utils/subagent_full_logging.py` 或 deepagents monkey-patch
- **功能**: SubAgent 的工具调用（execute/grep/read_file/analyze_image）结果实时 relay 回 orchestrator 显示，类似 Claude Code 的实时输出
- **技术路径**:
  1. fork deepagents 的 `start_async_task` + `check_async_task`，在 check 循环中加入 stdout 捕获
  2. 或用共享文件管道：SA 每次工具调用写管道，orchestrator tail 打印
  3. 或改写为 stream 模式：SubAgent 用 `stream()` 替代 `task()`，实时接收 thinking token
- **状态**: ⏳ 待实现（高成本）

---

## Phase 5: 系统稳定性加固 (v8.2.5 — 640880 稳定性审计)

> **背景**: 640880 测试案例暴露出安全规则误杀、函数签名不一致、Orchestrator 无限循环等系统性稳定性问题。

### P5.1 安全规则 Module-Aware 检查
- **文件**: `core/safety_invariants.py`
- **变更**:
  - SI-006: 从全文 regex 改为 Module 2 限定的 custom 检查 (`check_egfr_t790m_tki_recommendation`)
  - SI-004: EGFR TKI 药物类别按代分开，Module 2 否定上下文排除，段落级失败检测
  - 统一所有 custom 函数签名为 `(report_text, sa_outputs=None, ...)`
- **状态**: ✅ 已完成 (2026-05-06)
- **测试**: 7/7 测试用例通过

### P5.2 Orchestrator 防死循环机制
- **文件**: `agents/orchestrator_prompt.py`
- **变更**:
  - Submit 重试硬约束 (最大 3 次)
  - 禁止 CitedClaim Schema 修补委派给 SA
  - 治疗线语义统一 (`treatment_line` = 已完成线数)
- **状态**: ✅ 已完成 (2026-05-06)

### P5.3 治疗线语义统一
- **文件**: `schemas/v6_expert_schemas.py`, `agents/primary_oncology_prompt.py`
- **变更**: `treatment_line` Field 添加语义说明，SA prompt 添加示例指导
- **状态**: ✅ 已完成 (2026-05-06)

### P5.4 安全规则回归测试套件
- **功能**: 建立包含真实报告 + 合成边界场景的自动化回归测试
- **测试场景**: afatinib 推荐/历史/排除/停用/再挑战共 7 种
- **状态**: ⏳ 待从测试脚本中固化为 `tests/test_safety_invariants.py`

