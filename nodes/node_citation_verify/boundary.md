# node_citation_verify — Latent/Deterministic Boundary

## Deterministic ONLY

Every decision in this node is deterministic:

| Step | Logic | Why deterministic |
|------|-------|-------------------|
| Identify citations | `json.loads(final_report)["claim_citations"]` | Pure data extraction |
| Classify observation | `"Patient MRI" in citation or tool_name is None` | String match |
| Replay tool call | `REGISTRY[tool_name](**tool_args)` | Same args → same result |
| Check result | `"NOT FOUND" not in result and "ERROR" not in result` | String match |
| Set verified flag | Boolean assignment | Arithmetic |

## No LLM involvement

This node must never call any LLM. The "does text X exist in file Y" question is a
grep-equivalent operation, not a semantic judgment. The SA answered it already.

## Boundary with evidence-auditor SA

- **node_citation_verify**: physical traceability (does the source text exist?)
- **evidence-auditor SA**: EBM level correctness + support consistency (does the text actually support the claim?)

The auditor receives `final_report` with `verified` flags already set by this node.
It must NOT redo physical traceability. It should skip verified=True citations for
physical checks and focus on semantic consistency.
