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

## Implementation and verification status — 2026-11-16

- P1: model-aware DeepAgents compaction is registered; adapters without an optional writable `profile` no longer fall through to an unintended direct LLM call. Structured-output tests remain bounded.
- P2: evidence-handle and verbatim patient-quote local patches append exact Output revisions, preserve other clinical fields, and must pass mechanical admission followed by independent exact-output clinical review. A synthetic LangGraph test verifies one patch, one admission and one review with no whole-pharmacy regeneration.
- P3: initial and revision pharmacy contexts now use compact source/read discovery handles, with drug links derived from structured options, obligations and citation text. No full evidence text is included in the directory. `scripts/replay_pharmacy_projection.py` provides model/API-free replay of frozen state; physical receipts and source-hash inputs are unchanged.
- P5: graph nodes have concurrency-local execution counters; central LLM retries and provider watchdog callbacks record only request text character counts, duration where available, status/error class and available numeric token usage. Inner DeepAgent turns are counted at the callback boundary, not only at orchestrator fallback calls. `final_checks.json` contains bounded execution/revision/receipt counters and never prompt/report text.
- Replay of six available Case21 checkpoints is saved in `synthetic/harness_projection_replay_case21_20261116.json`. Example: `case21_closure_contract_20261105-case21-r1` reduced the legacy directory from 50,381 to 42,709 characters (168→53 projected receipts). A separate transport-retry terminal checkpoint grew to 82,178 characters for 33 open tasks (228→97 receipts), so P3 is not uniformly smaller and needs per-task observation in live runs.
- P4: `core/audit_reuse.py` binds per-claim verdict reuse to the exact claim evidence and clinical report wording. Changed/new claims receive independent audit; old partial/transport recovery remains on its exact-ID path. Graph tests cover unchanged verdict preservation, changed-evidence invalidation, complete/incomplete coverage and pending-only transport recovery. This is engineering reuse, not automatic clinical approval.
- Core unit tests: 610 passed, 1 skipped with two tests deselected because `workspace/traces/batch_runs` is a symlink to an unavailable external volume. Those two batch-runner tests are not claimed as passing.
- Pharmacy/evidence/report suites: 228 passed, 1 skipped; with the recommended orchestrator/state/prognostic tests, 256 passed, 7 skipped.
- **One bounded live synthetic probe** (`scripts/probe_live_pharmacy_patch.py`, `harness-local-patch-20261116-r3`) completed a real local patch (1,363 request characters) and independent exact-output review (3,384 request characters), preserving untouched fact checks and clearing mechanical binding. The independent reviewer returned `unresolved`, so terminal status remains `submitted_revision_unresolved`; no report or approval was manufactured. This verifies fail-closed live behavior, not a completed clinical case or universal patch acceptance. The probe ran from the reviewed base plus this working-tree implementation; its summary records that provenance explicitly.
- **Case21 bounded live run ended unresolved**: `harness-case21-worktree-20261116-r1` produced no report, pharmacy stage, audit or gate evaluation. The primary-oncology SA reached 231 recorded tool calls and three generations. Its V1 literal rejection, V2 treatment-history/reference defects, repeated 300-second stalls, broad structured-completion prompts (68,753/73,809 characters) and a 192,629-character clinical arbitration request were execution failures, not a clinical Gate rejection. A terminal `revise_sa` decision was dropped because no report existed. This run predates P4 and the direct formal-repair changes; it is not a clean frozen baseline or successful clinical case.
- **Formal repair implementation after that run**: `core/schema_repair.py` projects only the actual rejected Output and deterministic tool feedback, excludes evidence-body replay, and validates with the exact configured schema. `core/schema_recovery.py` allows one graph-scoped execution-only recovery after the ordinary budget, never for transport errors or pending exact reviews. `call_specialist` performs one direct structured correction without a new DeepAgent continuation; failure is terminal and success enters normal mechanical admission and independent exact-output review. Deterministic arbitration no longer sends the patient record for this machine-state decision. A LangGraph regression covers `revise_sa → direct correction → fresh valid Output → awaiting clinical review`, including the one-attempt stop.
- **Live Case21 checkpoint probe (2026-11-17)**: `scripts/probe_case21_schema_repair.py` uses a new thread and a re-keyed copy of the primary SA checkpoint, never resumes the old graph, never reruns evidence retrieval, and preserves original evidence provenance for binding. The corrected `harness-case21-schema-repair-20261117-r7` probe produced a schema-valid V2 Output in one direct repair, with **0 new SA tool calls**, `cns_penetrance_level=null` preserved, and a **76,767-character** structured request completed in **102.8 seconds**. Mechanical admission passed, physical evidence binding returned **0 findings**, and the independent exact-output reviewer returned `resolved` for the formal schema-repair task. The saved Output/review is in `synthetic/harness_case21_schema_repair_20261117_r7/`; source SQLite hashes were unchanged. A prior `r5` attempt failed closed on `APIConnectionError`, and `r6` was rejected as an evidence-scope probe error; neither is counted as success. This verifies the saved rejected-Output repair path, not a complete fresh case, pharmacy/report audit, Gate pass or universal clinical approval.
- Offline replay of Case21's 380-message primary trace produces a 64,009-character repair context with two deterministic feedback messages (1,343 characters), down from the earlier 95,806-character projection; the rejected clinical Output is retained intact. This is a prompt-size observation, not proof of model or clinical success.
- **Second live Case21 checkpoint probe**: `harness-case21-schema-repair-20261117-r8` again produced a valid V2 Output with zero new SA tool calls, zero binding findings and an independent `resolved` formal-review verdict. Provider-correlated telemetry records one **76,849-character** request completed in **107.3 seconds**, with provider-reported **41,016 prompt / 28,072 completion / 69,088 total tokens**. This is a large model output, not proof that request size is universally reduced or that provider token accounting matches local character counts. Full clinical and Gate approval remain unevaluated.
- **Early-rejection and transport follow-up**: the first still-rejected Output now enters one direct formal repair instead of resuming a full DeepAgent; an admitted Output cannot retrigger repair from stale rejection history. Scoped projections retain error paths and citation identities, remove evidence prose, fail closed on oversized structures, and require complete corrected Output validation. Provider retries use typed transport errors and suppress repeated large-request resends. Request IDs correlate start/terminal telemetry, duration and provider token usage when supplied. `tests/unit/test_harness_next_repairs.py` covers these boundaries; live first-error full-case behavior remains to be validated.
- **Full live Case17 execution**: `synthetic/harness_live_case17_20261118_r1/` used a new thread/SQLite/trace and the fixed Boyue/DeepSeek route. It ended unresolved after about 33 minutes, without a final report or Gates. The primary-oncology SA completed in one generation with 69 recorded tools (no Case21-style primary schema loop). Pharmacy completed two generations/84 tools and an exact 13-task review: 9 resolved and 4 unresolved. The saved task ledger then exposed an early-END routing defect. A bounded reviewed-local-patch route now avoids another whole-SA generation for eligible evidence/quote findings while retaining ordinary budgets for clinical findings.
- **Local Case17 probes**: `scripts/probe_case17_pharmacy_local.py` isolates unresolved pharmacy findings without rerunning the case. A one-finding patient-quote patch used a 1,028-character prompt and reached a complete independent review, but the reviewer correctly returned `unresolved`: the submitted quote was not demonstrated to be an original-chart substring. Deterministic continuation replay can clear physical binding, but does not itself establish clinical resolution. Withdrawn claims now require visible rationale/next-step disclosure instead of failing review projection merely because the claim is absent. These are fail-closed engineering checks, not a clinical approval. Next implementation work should replace free-model patient-quote guessing with exact source alignment and preserve one exact review per locally patched Output.
- No full batch has been run. P4 has no live full-case validation. Per-node budget/terminal-stop refinement and broader live case verification remain open; offline replay and synthetic live probes are not clinical or causal evidence. The required `/Volumes/LQ1000/TiantanBM_runtime` volume is unavailable, so probe artifacts are under this worktree's `synthetic/` directory. Checkpoint recovery still requires its reviewed-commit/source-fingerprint checks; this implementation is not implicitly authorized to resume an old Case21 checkpoint.

## Initial implementation slice

Start with P1 compaction configuration and P2 for evidence-handle/source-quote repairs. Keep broader local clinical patches, audit reuse and new batch execution behind separate reviewed changes. Do not launch a new full ten-case run before the slice has unit and bounded live verification.
