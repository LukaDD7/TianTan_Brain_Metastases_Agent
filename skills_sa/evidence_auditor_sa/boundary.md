# Latent / Deterministic Boundary: evidence_auditor_sa

| Sub-step | Latent (LLM) | Deterministic (Python / saved receipt) | Justification |
|---|---|---|---|
| Active claim enumeration | No | Yes — current final-report claim IDs only | Prevents omitted, duplicate, or invented audit identities. |
| External citation handling | No | Yes — explicit current-run receipt binding | A bare PMID or model summary is not executable evidence. |
| Guideline / PDF physical verification | No | Yes — saved source text, location, and hash validation | The original tool result is already execution-owned; no live replay is needed. |
| EBM level assessment | Yes | No | Study design and evidence role require methodological judgment. |
| Support consistency | Yes | No | Source-to-claim comparison requires semantic and clinical judgment. |
| Patient applicability | Yes | No | Requires case-specific clinical interpretation. |
| Report wording and citation role | Yes | No | The report-level auditor reviews current clinical wording and cross-module consistency. |
| EGR / SCR calculation | No | Yes | Python computes metrics from complete per-claim judgments. |
| Audit coverage | No | Yes | Every active claim must have exactly one valid judgment; all active claims are audited. |
| Transport recovery | No | Yes | Only failed pending claims are retried; unchanged completed claims are reused by exact fingerprint. |
| Revision-resolution review | Yes, in bounded task calls | Python validates exact identities and status | Overall and per-claim calls cannot fabricate revision closure. |
| Final safety gates | No | Yes | Existing deterministic hard gates decide release; ordinary evidence gaps remain reviewable findings. |
