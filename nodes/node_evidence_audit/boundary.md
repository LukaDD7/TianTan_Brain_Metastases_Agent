# Latent / Deterministic Boundary: node_evidence_audit

| Sub-step | Latent (LLM) | Deterministic (Python) | Justification |
|---|---|---|---|
| Deep agent invocation setup (config fetch, agent creation) | | YES | `get_sa_config()` + `create_deep_agent()` are deterministic factory calls |
| Citation extraction from report | YES (inside deep agent) | | Requires reading and parsing unstructured medical text — genuinely latent |
| EBM-level grading of cited evidence | YES (inside deep agent) | | Clinical judgment on evidence strength (RCT vs. case series) — latent |
| EGR score extraction from audit_output dict | | YES | `float(audit_output.get("egr_score", 0.0))` — simple dict read |
| EGR threshold comparison (>= 0.85) | | YES | `egr >= EGR_THRESHOLD` — numeric comparison |
| Fallback branch decision (_DEEPAGENTS_AVAILABLE) | | YES | Python boolean guard — deterministic |
| JSON parse of LLM response in fallback path | | YES | `re.search` + `json.loads` — deterministic parsing |
| audit_passed bool assignment | | YES | Derived directly from numeric comparison |
