# Latent / Deterministic Boundary: evidence_auditor_sa

| Sub-step | Latent (LLM) | Deterministic (Python / Tool) | Justification |
|---|---|---|---|
| Citation extraction from report text | YES — LLM identifies claim–citation pairs from unstructured MDT report prose | No | Claim extraction is a natural language understanding task with semantic ambiguity. |
| PMID citation handling | No | YES — gate-level citation replay / preserved upstream PubMed provenance | Evidence auditor SA does not directly own PubMed search in current V9 runtime; PubMed claims must carry upstream replayable `pubmed_search_skill` provenance. |
| Guideline / PDF text verification | No | YES — `pdf-inspector` tool call; grep on local NCCN/ESMO MD files | File content lookup is deterministic; result either matches or does not. |
| EBM level assessment | YES — LLM classifies study design (RCT vs. cohort vs. case-control vs. consensus) from abstract content | No | Study design classification requires reading comprehension and medical methodology knowledge. |
| Support consistency judgment | YES — LLM compares abstract content to agent claim and judges semantic alignment | No | Meaning-level comparison is a latent reasoning task; requires clinical knowledge. |
| EGR calculation (`verified / total`) | No | YES — deterministic Python arithmetic: `egr_score = verified_count / total_sampled_claims` | Division is arithmetic; must not be delegated to LLM inference. |
| Sampling strategy selection | YES — LLM selects which claims to fully audit vs. spot-check based on `verified` flags and risk profile | No | Risk-stratified sampling requires judgment about audit coverage sufficiency. |
| `pass_threshold` determination | No | YES — enforced by `node_evidence_audit`: `audit_passed = (egr_score >= EGR_THRESHOLD) and (scr >= 0.85) and not fabricated` | Threshold comparison is deterministic; LLM outputs `pass_threshold` in schema but node enforces final gate. |
| Revision suggestions text | YES — LLM generates natural language guidance for failing claims | No | Requires clinical editorial judgment about what corrections are needed. |
| Tool call budget enforcement | No | YES — host guardrail middleware enforces ≤ 50 tool calls | Hard safety constraint; LLM must honour guardrail stop signals. |
