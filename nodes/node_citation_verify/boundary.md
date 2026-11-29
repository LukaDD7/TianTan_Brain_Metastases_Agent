# node_citation_verify — Latent/Deterministic Boundary

## Deterministic only

| Step | Logic |
|------|-------|
| Identify citations | Read `json.loads(final_report)["claim_citations"]` |
| Classify patient observation | Apply the explicit patient-record and source-marker contract |
| Bind external evidence | Resolve the explicit handle to a valid current-run receipt |
| Check saved result | Require positive evidence and a permitted source |
| Check pinned provenance | Compare the claim's original source identity/hash with the saved receipt |
| Set verified flag | Record physical provenance only |

This node never calls an LLM or executes an evidence tool. `physical_replay_status` is a retained serialization field name; it describes saved-receipt validation, not a new tool execution.

## Boundary with evidence-auditor SA

- **node_citation_verify**: receipt identity, scope, source hash, policy, and positive saved result.
- **evidence-auditor SA**: evidence level, semantic support, patient applicability, and report-level clinical safety.

The claim auditor receives only the active claim batch, saved source excerpt, and patient record. It does not repeat physical receipt validation. Report wording and citation roles are reviewed once at report level.
