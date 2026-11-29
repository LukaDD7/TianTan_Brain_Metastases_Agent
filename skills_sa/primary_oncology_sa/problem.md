# Problem: primary_oncology_sa

## Goal

Provide a Primary Oncology Specialist SubAgent (SA) for the TiantanBM MDT that assesses
systemic tumor status, CNS drug penetrance, and targetable mutations, producing a
structured `PrimaryOncologyOutput` JSON to inform brain metastases MDT decision-making.

## Anti-goals

- Does **not** decide surgery details (resection extent, approach, craniotomy type) — that
  is the exclusive domain of the neurosurgery-specialist SA.
- Does **not** decide radiation details (Gy dose, fractionation, SRS vs WBRT) — that is the
  exclusive domain of the radiation-oncology-specialist SA.
- Does **not** perform imaging measurements (lesion diameter, midline shift, edema index) —
  that is the exclusive domain of the imaging-specialist SA.
- Does **not** call imaging tools (`analyze_image`, `pdf-inspector`, any VLM visual tool);
  primary tumor assessment does not involve radiological image analysis.
- Does **not** call `perioperative_safety_skill` or `drug_interaction_skill` — those belong
  to other specialists' skill lanes.
- Does **not** route or triage cases to other agents — routing is deterministic Python in
  `core/v9_orchestrator_graph.py::dispatch_stage_1`.

## Upstream

| Source | Field | Type |
|---|---|---|
| `MDTState` | `patient_input` | `str` — raw clinical record text passed by the orchestrator |
| `MDTState` | `triage_flags` | `dict` — includes `primary_tumor_known: bool` flag set by triage resolver |

The orchestrator invokes this SA via `call_specialist(state: AgentCallState)` during
**Stage 1** (parallel with imaging-specialist and molecular-pathology-specialist).
The SA receives `patient_input` as a `HumanMessage` string; it does not read files
from disk unless the patient record is unavailable in the message.

## Downstream

| Consumer | Field Written | Type |
|---|---|---|
| `MDTState.sa_outputs` | `{"agent": "primary-oncology-specialist", "output": PrimaryOncologyOutput.model_dump()}` | `List[dict]` — appended via `operator.add` reducer |
| `node_cross_validate` | reads `sa_outputs` | pure-Python cross-agent validator (`tools/cross_agent_validator.py`) |
| `conflict_calculator` | reads `sa_outputs` | KDP vote aggregation for Kendall-W conflict score |

The `operator.add` reducer on `sa_outputs` means this SA's output is **appended**, not
overwritten, enabling safe concurrent execution alongside other Stage 1 specialists.

## Context Resolutions

- `PrimaryOncologyOutput` schema source: `schemas/v6_expert_schemas.py` lines 192–232.
- `KDPVote` schema source: `schemas/v6_expert_schemas.py` lines 130–144.
- Skill files: `skills/_agent_sources/primary-oncology/{cns-drug-db,oncokb-query,pubmed-search}/SKILL.md`.
- SA registration: `core/sa_configs.py` with `skills_subdir="primary-oncology"`.
- Stage assignment: `core/v9_orchestrator_graph.py` line 114 — primary-oncology is Stage 1.
- System prompt source: `skills_sa/primary_oncology_sa/SKILL.md`.
