# Latent / Deterministic Boundary: phase3_gates

| Sub-step | Latent (LLM) | Deterministic (Python) | Justification |
|---|---|---|---|
| Gate 1: audit quality comparison (EGR >= 0.85, support consistency >= 0.85 when present, auditor pass_threshold not false) | | YES | Pure dict/float comparison; no judgment required |
| Gate 1: gate_1_passed bool assignment | | YES | Derived directly from deterministic audit quality comparison |
| Gate 2: JSON parse of final_report | | YES | `json.loads` — deterministic |
| Gate 2: Required section presence check | | YES | Dict key existence check — `report_dict.get(k)` for 4 keys |
| Gate 2: missing list construction | | YES | List comprehension over a fixed required_keys set |
| Gate 3: Safety invariant checks (15 total) | | YES | `run_safety_check` in core/safety_invariants.py uses regex/rule-based logic only |
| Gate 3: Critical violation count | | YES | `len(result["critical_violations"])` — deterministic |
| Gate 3: gate_3_passed bool assignment | | YES | `len(critical) == 0` — deterministic |
| Gate 3: safety_audit_json serialisation | | YES | `json.dumps(result)` — deterministic |
| Routing decision after Gate 1 | | YES | `route_after_gate_1` returns "node_gate_2" or END |
| Routing decision after Gate 2 | | YES | `route_after_gate_2` returns "node_gate_3" or END |
| Report regeneration on failure | NOT HERE | | Out of scope — gates are read-only |
