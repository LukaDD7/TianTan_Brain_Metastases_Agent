# Oncology pharmacy review

Enable with `--pharmacy-review-v1`; final report payload is 3.0.0 and systemic
V2 is implied. Default V1/V2 execution keeps its existing specialist sequence.
The pharmacy review runs after clinical Stage 2, binds all latest upstream
content/revisions and is reused only when those inputs remain unchanged.

The source clinical options are not edited by pharmacy. A separate authored
review contains option-linked implementation conditions, patient fact checks,
evidence obligations and requests for clinical changes. Workflow validation
checks structure, actual tool receipts and identified source candidates;
clinical approval remains outside that deterministic result.

The independent clinical auditor reads actual receipts and returns typed
findings. Major source defects can reach the responsible specialist before
spending report rewrite attempts. Targeted revision budgets remain bounded.
All deterministic safety invariants always execute, including when a semantic
auditor emits an empty violations list.

## Test Evidence

2026-10-18, conda tiantan_mac, PYTHONPATH=.

- Pharmacy unit cases in the final regression: 39 passed.
- `python -m pytest -q skills_sa/oncology_pharmacy_sa/tests/integration`: 1 passed,
  1 skipped (explicit live Azure execution is opt-in). This uses the real full
  graph, SQLite checkpoint, reducer aggregation, current-review reuse and an
  upstream revision reaching the pharmacy refresh node.
- Explicit `RUN_LIVE_PHARMACY=1` synthetic Azure integration: 1 passed, 25.69s
  test body (28.73s suite), including initial review and a changed-input revision
  on the same real checkpoint. Model gpt-5.4-nano-2026-03-17 returned both;
  revision extraction used a newly accepted Output tool call and a new source
  hash. It is a structured execution check, not clinical validation. The later
  deterministic drug/receipt and policy-state guards are covered by unit tests.
- Before transport repair, repository regression: `632 passed, 2 skipped in 3.59s`. Skips are the
  explicit live pharmacy test (executed separately above) and the existing
  OncoKB opt-in live test. Initial failure was an
  obsolete expectation that semantic findings replace all Python warnings;
  changed to retain semantic observations alongside deterministic findings.

- After the separately contracted transport repair: `644 passed, 2 skipped in
  10.82s`, including 12 real-SDK transport configuration tests without network.
  A real identical chairman request completed in 138.72s with a 600s timeout.
  The actual checkpoint continuation used the explicit 600s/SDK-0 adapter and
  saved a V3 research report with unresolved gates. The subsequent source
  configuration repair was unit/regression tested; it was not a second claimed
  full-case run. See pharmacy_review_v1/RETRY_20261018.md for exact scopes.

Final regression command:
`PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q tests/unit nodes/*/tests/unit skills_orchestrator/triage_skill/tests/unit skills_sa/*/tests/unit skills/clinical_evidence_retrieval/tests/unit skills/universal_bm_mdt_skill/tests/test_format_report.py skills/prognostic_scoring_skill/tests/test_calculate_ds_gpa.py skills_sa/oncology_pharmacy_sa/tests/integration`

Detailed JUnit, live synthetic record and clinical run receipt remain in ignored
workspace/traces/pharmacy_contract_v1. Case16 full-flow results and final source
fingerprints are recorded in docs/v9/contracts/pharmacy_review_v1/IMPLEMENTATION.md
and its manifest when the run finishes; this document does not assert a case pass.
