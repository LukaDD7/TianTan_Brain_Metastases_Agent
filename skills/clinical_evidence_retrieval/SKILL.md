---
name: clinical_evidence_retrieval
description: "Unified retrieval over the local clinical-guideline corpus. Replaces legacy ls/grep/sed-style guideline access with list_evidence_corpora, search_evidence, and fetch_evidence_passage. Use when the subagent needs guideline-grade or review-grade text for recommendations, dose, diagnostic, gene, trial, PK, or safety context."
allowed_tools: ["list_evidence_corpora", "search_evidence", "fetch_evidence_passage"]
---

# clinical_evidence_retrieval

## When to use
Call these tools whenever the subagent needs to inspect or cite a local
practice-tier guideline (NCCN, ESMO, ASCO/SNO) or review-tier reference.
The agent chooses the relevant `corpus_id`; Python only provides bounded,
auditable file access.

## How to use
Use the three tools as an audit-friendly replacement for `ls`, `grep`,
and `sed -n` over local guidelines:

1. `list_evidence_corpora()` when you need to see available guideline sources.
2. `search_evidence(query, corpus_id, max_results)` to find candidate passages
   in one selected guideline.
3. `fetch_evidence_passage(corpus_id, start_line, end_line)` to expand a
   hit's context by physical line range before citing it. The tool caps each
   fetch at 100 physical lines so the agent gets enough local context without
   reading an entire guideline chapter at once.

For `search_evidence`, use scalar arguments:

- `query` — the clinical phrase you want substring-matched, e.g.
  `"EGFR exon 19"`, `"stereotactic radiosurgery"`, `"30 Gy"`.
- `corpus_id` — choose this from `list_evidence_corpora()`, e.g.
  `nccn_cns`, `eano_esmo_bm`, `esmo_nsclc_oncogene`, or an
  `auto_*` discovered document.
- `max_results` — cap returned windows. Default is usually enough; the tool
  never returns more than 50 candidate windows for one query.

## What you must not do
- Do not use filesystem or shell tools for guideline lookup. Use these
  registered tools so `node_citation_verify` can replay the evidence path.
- Do not assume guidelines cannot mention genes, drug efficacy, PK, or trial
  data. You may search guideline text for any clinically relevant phrase.
  Use PubMed/OncoKB/drug labels as additional sources when primary literature
  or molecular annotation is needed.
- Do not cite a broad hit without checking the local context. If the hit
  is short or ambiguous, call `fetch_evidence_passage` around its
  `line_range` and cite that fetched passage.
- If `stop.reason="too_many_hits"`, do not inspect results one by one. Narrow
  the query by adding a concrete drug/gene/modality/dose, choosing a more
  specific corpus, or changing from a generic term like `"brain metastases"` to
  the clinical decision phrase you need.

## Return shape
A JSON-encoded `SearchEvidenceResult` with fields:
- `hits`: list of `{text, provenance{corpus_id,path,line_range,tier_hit}}`
- `stop`: optional `{reason, message, route_to}`
- `tier_searched`, `corpora_searched`: audit fields

Legacy selected-page lexical access is deterministic. Full-PDF hybrid access is pinned to the snapshot and encoder version; preserve the actual execution receipt, including semantic fallback status, for audit replay. Retrieval relevance is not clinical verification.

## Where output goes
Pass `hits[*].provenance` upward into your reasoning trace verbatim.
For final citations, prefer the final supporting tool call:
`tool_name="fetch_evidence_passage"` with `tool_args` containing `corpus_id`,
`start_line`, and `end_line`. If the search hit itself is already sufficiently
specific, `tool_name="search_evidence"` remains valid with `tool_args`
containing `query`, `corpus_id`, and `max_results`.


## 完整PDF共享证据库（1.0.0-rc.1）

如本次profile提供doctor_full_*文档，先用list_evidence_corpora查看33篇共享目录和日期/质量标记，再按本专科问题调用search_evidence；corpus_id为空可显式跨全文库检索。结果的retrieval_mode/semantic_status说明是否使用真实本地向量，排名不是证据等级。无命中时缩短问题、中英改写或选文档直接读页，不能断言没有证据。

read_evidence_page(corpus_id,pdf_page)读取物理页并提供全文行范围/相邻页提示；超过100行用fetch_evidence_passage续读。遇扫描表、剂量单位、跨页表、脚注或OCR矛盾，调用view_evidence_page查看真实原图，并追读邻页。图像工具失败时不得声称已目视核验。自动表格识别和OCR均不等于临床认证。

当前来源全量可见，不等于全量适用。publication_date_unverified、after_knowledge_cutoff、异病种/仅摘要等标记必须审查；未核实日期或晚于知识截止的资料不能当作满足时效的正面依据。CitedClaim优先绑定实际读过的fetch/read/view工具回执与document/page/line/hash；多模态摘要或目录不能冒充原文。全文库不能替代缺失的患者数据、适用药品标签或联合方案。各专科按自己的临床责任查阅，最终审计独立完成。
