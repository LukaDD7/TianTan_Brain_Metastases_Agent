# node_citation_verify — Problem Statement

## Why this node exists

Prior to this node, the evidence-auditor SA was asked to:
1. Re-search the guideline files for each citation — re-doing work the SA already did
2. Use LLM judgment to match paraphrased claims against guideline text — inherently unreliable

This violates the Latent/Deterministic boundary. Physical citation traceability is a
deterministic question: "does this text exist at this location?" The SA already answered
it by calling the tool. This node replays that exact call.

## What it does

For each `CitedClaim` in `final_report.claim_citations` that carries `tool_name + tool_args`:
- Calls `CITATION_TOOL_REGISTRY[tool_name](**tool_args)` exactly
- If the result is non-empty and not "NOT FOUND": `verified = True`
- Rewrites `final_report` with updated `verified` flags before the auditor SA runs

## Anti-goals

- MUST NOT use an LLM for any decision in this node
- MUST NOT modify `tool_args` before replaying (replay must be exact)
- MUST NOT fail silently — citations with missing `tool_name` are marked `verified=False`, not skipped
- MUST NOT call any tool more than once per citation

## Invariants

1. Pure Python — no LLM, no deepagents
2. Deterministic — same inputs always produce same outputs
3. Tool registry is closed — only the 5 guideline tools are allowed
4. Patient observation citations (`tool_name=None`, citation contains "Patient MRI") → `verified=True` at Level 4
5. PMID citations (`tool_name=None`, citation starts with "PMID:") → `verified=False` (no pubmed tool available)
6. Result written to `final_report` (in-place JSON update), not a separate state field
