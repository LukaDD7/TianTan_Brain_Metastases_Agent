# Problem: molecular_pathology_sa

## Goal
Interpret NGS/IHC molecular testing results via mandatory OncoKB queries to determine targetable mutations and molecular testing requirements, producing a structured MolecularOutput JSON for downstream MDT orchestration.

## Anti-goals
- Does NOT decide local therapy modality (SRS, WBRT, surgery) — that belongs to radiation_sa and neurosurgery_sa.
- Does NOT perform or interpret imaging — that belongs to imaging_sa.
- Does NOT generate final systemic therapy recommendations — it only surfaces evidence levels for KDP voting.
- Does NOT fabricate OncoKB evidence from pre-training memory — all evidence must be retrieved via live tool calls.

## Upstream
- **patient_input** (str): Raw unstructured patient medical record text, sourced from MDTState.patient_input.
- **ngs_report_text** (str, optional): Structured or free-text NGS/IHC/FISH/PCR report, if separately supplied.

## Downstream
- **sa_outputs** in MDTState: appended via `operator.add` reducer as `{"agent": "molecular-pathology-specialist", "output": <MolecularOutput dict>}`.
- Consumed by `node_orchestrator_review` for MDT report assembly and by `node_cross_validate` for KDP conflict detection.

## Context Resolutions
- OncoKB evidence levels (Level 1–4) map to FDA-approved therapy → experimental. Only Level 1/2 support strong KDP votes.
- `further_testing_required=True` combined with `kdp_votes[molecular_testing_need]` drives dispatch of reflex testing orders.
- `pdf-inspector` is explicitly forbidden in this SA (molecular pathology does not involve imaging or guideline PDF inspection).
