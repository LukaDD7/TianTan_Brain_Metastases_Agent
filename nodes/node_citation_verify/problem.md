# node_citation_verify — Problem Statement

## Why this node exists

Specialist agents already execute evidence tools during their clinical work. Repeating those requests to verify a citation wastes time, can return different external content, and does not prove that the new result supported the original claim.

Physical citation traceability is deterministic: the claim must identify an execution-owned receipt saved in this run, and that saved result must contain the pinned source and positive evidence.

## What it does

For each external `CitedClaim` in `final_report.claim_citations`:
- Requires an explicit `evidence_handle` or `evidence_receipt_id`.
- Binds the claim to a valid receipt from the current run and allowed specialist scope.
- Validates the saved result, permitted tool/source, and pinned source identity/hash.
- Sets `verified` for physical provenance only; it never judges clinical support.
- Rewrites `final_report` with the validation flags before semantic auditing.

No tool is executed and no external service is contacted. A model-written positive summary cannot replace a missing or invalid receipt.

## Anti-goals

- MUST NOT use an LLM, deepagent, live tool replay, or network request.
- MUST NOT recover a missing handle from matching tool arguments.
- MUST NOT treat empty, failed, or blocked retrieval as positive evidence.
- MUST NOT silently skip an unbound external citation.

## Invariants

1. Pure deterministic Python; identical claims and saved receipts produce identical results.
2. External claims require explicit execution-owned receipt binding.
3. Properly identified patient observations remain separate from external evidence.
4. Bare PMIDs and preserved summaries are not executable evidence.
5. Results are written to `final_report`; semantic support and patient applicability remain the claim auditor's responsibility.
