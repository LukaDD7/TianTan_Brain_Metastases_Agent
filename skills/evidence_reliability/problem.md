# Reliable evidence handoff

Case16 retained successful full labels, but large single-line responses hid their receipt IDs. Duplicate-call events displaced successful evidence handles, claims omitted execution bindings, removed sources reappeared, and independent auditor receipts were not persisted.

## Context Resolutions

Read-only replay: workspace/traces/full_corpus_rag_20261019/receipt_handoff_diagnosis_20261019.json. Existing source and real SQLite traces establish the contracts; no new SDK/library APIs are required. Frozen algorithm contract: docs/v9/contracts/evidence_reliability_v1/ALGORITHM_CONTRACT.md.

## Anti-goals

No invented local Chinese labels, patient values, clinical gold or clinician approval. No replacement of clinical reasoning with keyword rules. Original corpus/parser/model snapshot remains immutable. Legacy protocol stays replayable.

## Goal
Make actual evidence discoverable, readable and bound across revisions without promoting physical identity into clinical support.

## Upstream
Executed tools, immutable doctor PDFs, existing run contexts, ReceiptStore and source specialist claims.

## Downstream
SA revision feedback, current report claims, independent auditor, graph gates and final artifact checks.
