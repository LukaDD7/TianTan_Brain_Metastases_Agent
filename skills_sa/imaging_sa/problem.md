# Problem: imaging_sa

## Goal
Provide a neuroradiology specialist sub-agent (SA) for the TiantanBM MDT that extracts objective geometric parameters (max lesion diameter, lesion count, midline shift, mass effect level, edema index) from brain imaging reports and outputs a validated ImagingOutput JSON — serving as the physical measurement bedrock for downstream surgical and radiation specialists.

## Anti-goals
- Does NOT recommend treatment of any kind (no "建议手术", "建议放疗", no medication advice).
- Does NOT interpret clinical meaning or provide prognostic statements.
- Does NOT route or dispatch other agents — that is the deterministic responsibility of `triage_resolver.py` and `dispatch_stage_1` in the orchestrator graph.
- Does NOT produce free-form narrative reports — output is strictly structured ImagingOutput JSON.
- Does NOT access molecular/genomic data, systemic therapy guidelines, or oncology literature outside of imaging physics.

## Upstream
- **Type**: `PatientInput` (text + optional PDF path)
- **Source**: `MDTState["patient_input"]` — populated by the orchestrator before `dispatch_stage_1` fires.
  - `patient_text: str` — raw clinical text or pasted imaging report content
  - `pdf_path: Optional[str]` — path to an MRI/CT report PDF if provided by the referring team

## Downstream
- **Consumer**: `MDTState["sa_outputs"]` (append-only list via `operator.add` reducer)
- **Shape**: `{"agent": "imaging-specialist", "output": ImagingOutput.dict()}`
- **Next consumers**: `neurosurgery-specialist` (reads `max_diameter_cm`, `midline_shift`, `mass_effect_level`), `radiation-oncology-specialist` (reads `lesion_count`, `max_diameter_cm`), `node_cross_validate` (pure Python cross-checker reads all SA outputs).

## Context Resolutions
- ImagingOutput schema sourced from `schemas/v6_expert_schemas.py` lines 151–186 (v7.0).
- KDPVote valid ids confirmed from `KDPVote.kdp_id` field description: `local_therapy_modality`, `surgery_indication`, `systemic_therapy_class`, `treatment_urgency`, `molecular_testing_need`.
- Imaging SA is always dispatched (unconditionally added to `stage_1_agents` in `triage_resolver.py` line 14).
- `dispatch_stage_1` in `v9_orchestrator_graph.py` sends all `stage_1_agents` (which include `"imaging-specialist"`) via `Send("call_specialist_stage_1", ...)`.
- Skills directory for imaging SA: `skills/_agent_sources/imaging/` — contains only `pdf-inspector`.
