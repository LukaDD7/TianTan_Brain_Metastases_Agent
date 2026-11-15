# V9 Harness Efficiency and Bounded Delivery Plan — 2026-11-15

## Objective

Reduce avoidable model/context/review work while preserving exact evidence, independent clinical review and truthful terminal delivery. The goal is a measurable live improvement in time-to-audited-report, not a larger retry budget or a lower quality threshold.

## Evidence from current runs

- Case17: pharmacy revisions 0–10, 235 pharmacy tool calls, largest recorded pharmacy prompt ~162k tokens, 23 report revisions.
- Case33: pharmacy revisions 0–8, task count 16→70, three report generations, third audit incomplete at two-hour timeout.
- Case21: pharmacy revisions 0–2, complete report and audit, EGR 0.982 / SCR 0.896, Gate 1 passed with later gates unexecuted.
- Current default DeepAgents 0.5.3 summarization without model profile starts at 170k tokens and keeps six messages. Large tool-result offload exists, but revision prompts repeatedly include full history and broad context.

## Non-negotiable boundaries

1. No automatic `resolved`, `direct`, clinical approval or citation manufacture.
2. Mechanical receipt/binding admission remains separate from independent exact clinical review.
3. Local patches must preserve all untouched fields, exact Output history and evidence provenance.
4. New/changed findings are reviewed; unchanged exact findings are not re-purchased for review.
5. Terminal `stop`, incomplete audit, unavailable Output and exhausted generation budgets cannot be bypassed.
6. Research reports may be delivered with explicit unresolved status; incomplete execution cannot be relabelled as passed.
7. Every live case uses an independent thread/SQLite/trace, reviewed commit, identical model routes and evidence manifest. Recovery and new frozen batch results are reported separately.

## Work packages

### P1 — Model-aware bounded compaction

- Supply the actual Boyue/DeepSeek model profile where supported.
- Add deterministic early tool-argument truncation and summarization settings.
- Preserve structured task identities and physical evidence handles in Python state, not free-text summaries.
- Do not stack a second DeepAgents summarizer.

### P2 — Targeted local pharmacy patch path

- Support bounded patches for evidence-handle/source-quote and narrowly scoped non-clinical execution corrections.
- Supply only the target field, relevant source/read instructions and existing output fragment, rather than the full clinical bundle.
- Reuse the existing structured Output and append a new exact generation; never mutate immutable historical records.
- Revalidate schema, physical binding and workflow projection before exact review.
- Do not use local patches to invent a dose, recommendation, prognosis or clinical conclusion.

### P3 — Task-scoped evidence projection

- Replace broad receipt-index repetition with finding/drug/source-filtered discovery metadata.
- Read full text only through actual `fetch_evidence_receipt` executions.
- Preserve append-only physical receipts and replay exact reads instead of re-querying when valid.

### P4 — Review and report audit reuse

- Preserve exact resolved/blocked verdicts for unchanged findings.
- Audit only changed report claims plus clinically affected context; retain identities and receipts for unchanged claims.
- Stop after repeated identical defects or non-improving audit cycles and save the truthful research/incomplete outcome.

### P5 — Runtime/resource controls and observability

- Keep `TIANTAN_SA_DEBUG=0` default; SQLite and physical receipts remain the audit trail.
- Store new runtime data under `/Volumes/LQ1000/TiantanBM_runtime`.
- Record per-node execution counts, prompt sizes where available, revision counts, receipt counts and terminal reasons.
- Avoid duplicate patient/context/receipt payloads and unbounded console logging.

## Verification ladder

1. Unit tests for context compaction, patch identity, untouched-field preservation, exact review routing, and fail-closed terminal behavior.
2. Synthetic end-to-end test: local patch → physical admission → independent review → report/audit or truthful terminal stop.
3. Real read-only replay of a saved failing case to confirm reduced prompt payload and no duplicate generation.
4. Live bounded case test with real LLM, recording actual execution/audit/report outcome and resource use.
5. Compare against same-case baseline only where model route/evidence/input are identical; otherwise label results as non-randomized reference, not causal proof.
6. Deliver a short doctor-question assessment only for fresh research reports, including unsupported judgments and remaining deficiencies.

## Initial implementation slice

Start with P1 compaction configuration and P2 for evidence-handle/source-quote repairs. Keep broader local clinical patches, audit reuse and new batch execution behind separate reviewed changes. Do not launch a new full ten-case run before the slice has unit and bounded live verification.
