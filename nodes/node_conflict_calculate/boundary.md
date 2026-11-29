# Latent / Deterministic Boundary: node_conflict_calculate

| Sub-step | Latent (LLM) | Deterministic (Python) | Justification |
|---|---|---|---|
| KDP vote extraction from sa_outputs | | YES | Structural dict traversal — `entry["output"]["kdp_votes"]`; no ambiguity |
| Filter entries without kdp_votes | | YES | Simple `isinstance` + `.get()` guard; no judgment required |
| Agreement rate per KDP | | YES | `Counter` majority calculation — pure arithmetic |
| Cohen's kappa computation (pairwise) | | YES | Formula: `(po - pe) / (1 - pe)` — closed-form math |
| Kendall's W approximation | | YES | Mean of per-KDP agreement rates — closed-form approximation |
| Routing decision (debate vs review) | | NOT HERE | Belongs to `route_after_phase_1_5` in orchestrator_graph.py |
| Conflict interpretation / resolution | NOT HERE | | Debate node + orchestrator review own this; node only quantifies |
