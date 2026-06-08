# Case8 E2E Root Cause Notes

Session: `workspace/traces/mdt_session_e2e_set1_case8_crc_605525`

Scope: root-cause record only. Rendering fixes are handled separately from SA
clinical behavior, citation post-processing, and audit/gate semantics.

## Rendering Layer

- `report.md` showed multiple Primary Oncology revisions because the CLI Markdown
  writer passed raw `sa_outputs` history into the formatter instead of the latest
  output per agent.
- The formatter rendered raw `reasoning`, list, and dict fields directly in
  Module 2. This exposed scratchpad-style text (`Step1`, revision notes), Python
  representations, and hard truncation markers (`...`) in the doctor-facing
  report.
- Root files:
  - `core/v9_orchestrator_graph.py`
  - `skills/universal_bm_mdt_skill/scripts/format_report.py`
- Follow-up todo: add an HTML report renderer from the same structured JSON once
  Markdown/citation semantics are stable. HTML should be a presentation target,
  not a new clinical synthesis path.

## Primary Oncology Osimertinib Drift

- Case8 is colorectal cancer with KRAS G12V, but Primary Oncology queried
  `osimertinib` CNS/label tools.
- Root cause is prompt/tool-contract drift: Primary Oncology skill examples use
  osimertinib as a CNS/targeted therapy example, while the "candidate drug"
  definition is not constrained tightly enough to patient-specific current drugs,
  valid tumor/mutation-specific OncoKB therapy options, or explicitly recommended
  systemic drugs.
- Root files:
  - `skills_sa/primary_oncology_sa/SKILL.md`
  - `skills_sa/primary_oncology_sa/tools.md`
  - `skills_sa/primary_oncology_sa/boundary.md`
  - `skills/cns_drug_db_skill/SKILL.md`

## CNS Drug Database Contract Limits

- `cns_drug_db_skill` is a deterministic lookup against
  `skills/cns_drug_db_skill/data/cns_penetration_db.json`, not an online CNS
  penetrance API and not a comprehensive pharmacology knowledge base.
- The local JSON currently contains a small manually curated set of drugs. A
  `status=no_hits` result means "not curated locally"; it must not be interpreted
  as no CNS penetration, no CNS efficacy, or no literature.
- The skill documentation previously implied a single `penetrance_class` decision
  field, but the tool actually returns heterogeneous evidence fields such as
  `csf_plasma_ratio`, `csf_penetration`, `cns_orr_percent`, `cns_pfs_improvement`,
  and PMIDs. This could encourage oversimplified interpretation of CNS activity.
- Required fallback for out-of-cache drugs is explicit literature/label retrieval
  for the same patient-specific candidate drug: guideline/review corpus search,
  PubMed PK/intracranial efficacy search, and drug label lookup where relevant.
- Fix direction: local CNS DB PMIDs are treated as evidence pointers, not final
  proof. `pubmed_fetch_pmids_skill(pmids=[...])` replays those PMIDs exactly
  before the local CNS value can be used as positive evidence; drugs absent from
  the local DB route to guideline/review search plus bounded
  `pubmed_search_skill` query fanout for the same patient-specific candidate.
- Candidate-drug audit direction: Primary Oncology now carries a structured
  `candidate_drug_list`. The preflight scanner compares explicit drug-specific
  tool calls such as CNS DB, drug label, and ClinicalTrials drug lookups against
  this list. Mismatches are soft SA contract signals for targeted revision, not
  tool-level hard rejects or pipeline termination.
- Root files:
  - `skills/cns_drug_db_skill/SKILL.md`
  - `skills/cns_drug_db_skill/data/cns_penetration_db.json`
  - `skills/molecular_evidence_tools/scripts/api_tools.py::cns_drug_db_skill`
  - `schemas/v6_expert_schemas.py::CandidateDrug`
  - `core/v9_orchestrator_graph.py::_scan_sa_evidence_coverage`

## Patient Observation Citation Type Drift

- Patient MRI observations were preserved with `citation_type` values such as
  `local_guideline` or `pubmed`.
- Root cause: citation normalization copies SA-provided `claim_type` and
  `citation_type` without deterministic correction for patient-record facts.
  The verifier recognizes patient observations and marks them verified, but does
  not normalize their type.
- Root files:
  - `core/v9_orchestrator_graph.py::_normalise_citation`
  - `nodes/node_citation_verify/scripts/verify_citations.py`

## Duplicate Physical Citations

- The final citation table retained duplicate OncoKB and DailyMed sources from
  different SAs.
- Root cause: citation identity includes `source_agent`, so the same physical
  source cited by two specialists is treated as distinct.
- Root files:
  - `core/v9_orchestrator_graph.py::_citation_identity`
  - `core/v9_orchestrator_graph.py::_merge_report_citations`

## Misattached Inline Citation For Evidence Gaps

- A sentence about the CNS penetration evidence gap for the current regimen was
  cited to the DailyMed capecitabine label.
- Root cause: deterministic inline citation backfill scores lexical overlap and
  drug-name synonyms. Because the sentence mentions capecitabine, a capecitabine
  label citation can win even when the claim is a whole-regimen CNS evidence gap,
  not a capecitabine safety-label claim.
- Root files:
  - `core/v9_orchestrator_graph.py::_citation_relevance_score`
  - `core/v9_orchestrator_graph.py::_ensure_high_risk_inline_citations`

## Audit/Gate Weak-Support Pass

- Auditor noted that a claim about the `>3 cm` surgery threshold was only partly
  supported by the patient MRI citation, but still set `support_consistency=true`
  and `pass_threshold=true`.
- Root cause: `node_citation_verify` can preserve EGR with a positive
  `source_core_summary`; the auditor is instructed to treat `verified=true`
  physical traceability as mostly satisfied; Gate 1 consumes EGR/SCR/pass fields
  and does not promote `revision_suggestions` or warning comments to blocking
  quality failures.
- Root files:
  - `nodes/node_citation_verify/scripts/verify_citations.py`
  - `skills_sa/evidence_auditor_sa/SKILL.md`
  - `core/v9_orchestrator_graph.py::_audit_quality_metrics`
  - `core/v9_orchestrator_graph.py::node_gate_1`
- Soft-fix direction: free-text weak-support or revision signals from the auditor
  now become `gate_1_soft_warnings` when deterministic EGR/SCR metrics otherwise
  pass. These warnings route back to Orchestrator report revision while the report
  revision budget remains, and continue with warnings after budget exhaustion.
  They do not grant the auditor absolute veto power over passing deterministic
  metrics.

## Molecular Tumor-Context Drift And Evidence Role Pollution

- New Case8 E2E session `mdt_session_c2f1607f` passed all gates, but Molecular
  Pathology carried non-patient evidence into the final report:
  - `KRAS G12V` was queried in `Non-Small Cell Lung Cancer` even though the case
    is colorectal cancer brain metastasis and the lung lesion is described as
    favoring colorectal metastasis.
  - The NSCLC OncoKB `daraxonrasib` result entered Module 2 and the verified
    citation table. Orchestrator noted it was not applicable to CRC, but the
    evidence still polluted the final evidence inventory.
  - `Tucatinib` and `Trastuzumab` labels were fetched despite ERBB2 being a
    missing test rather than a patient-positive biomarker.
- Root cause:
  - The Molecular SA skill required an OncoKB-style `tumor_type`, but did not
    state that it must be bound to the patient's diagnosed primary/pathology
    context.
  - `therapy_options` did not require explicit classification as
    patient-specific, rejected/resistance, comparator-not-applicable,
    testing-contingent, or investigational.
  - The label lookup rule was too broad: any OncoKB-returned or listed candidate
    could trigger label lookup before the drug had a patient-specific or rejected
    evidence role.
  - Gate 1 verified physical replay and textual support, not clinical
    applicability of a citation's tumor context.
- Fix direction:
  - `MolecularTherapyOption` now includes `evidence_role`,
    `tumor_context_compatible`, and `applicability_notes`.
  - `DrugSafetyDisclosure` now includes `evidence_role` and `query_basis`.
  - Molecular Skill/tool/boundary docs now forbid cross-tumor OncoKB queries
    unless explicitly framed as comparator/testing-contingent evidence, and
    forbid HER2-directed labels based only on missing ERBB2 testing.
  - SA preflight now emits soft revision signals for non-patient OncoKB
    `tumor_type`, therapy options that are off-context but not classified as
    comparator/testing-contingent/rejected, and drug labels not tied to
    `therapy_options`, `drug_safety_disclosures.query_basis`, or rejected
    alternatives.
  - Gate 1 now adds report-level soft warnings when final `claim_citations`
    contain replayable but clinically off-context OncoKB evidence.
- Root files:
  - `skills_sa/molecular_pathology_sa/SKILL.md`
  - `skills_sa/molecular_pathology_sa/tools.md`
  - `skills_sa/molecular_pathology_sa/boundary.md`
  - `schemas/v6_expert_schemas.py::MolecularTherapyOption`
  - `schemas/v6_expert_schemas.py::DrugSafetyDisclosure`
  - `core/v9_orchestrator_graph.py::_scan_sa_evidence_coverage`
  - `core/v9_orchestrator_graph.py::_final_report_applicability_warnings`

## HTML Report Renderer

- Markdown remains useful for diff/debug, but repeated Case8 failures show that
  it is fragile for clinician-facing tables, nested provenance, long drug
  labels, and citation text containing brackets.
- Fix direction: `report.html` is now generated deterministically from the final
  JSON alongside compatibility `report.md`. The HTML renderer escapes all text
  boundaries with `html.escape`, uses real tables and `<details>` blocks, and
  lets CSS handle long labels instead of truncating or reinterpreting square
  brackets as Markdown syntax.
- Verified on existing `mdt_session_c2f1607f/report.json`: generated
  `workspace/traces/mdt_session_c2f1607f/report.html`; no `[REF-` residual,
  DailyMed bracketed temozolomide label remained intact, and the label was not
  truncated.
- Root files:
  - `skills/universal_bm_mdt_skill/scripts/format_report.py::generate_html_report`
  - `core/v9_orchestrator_graph.py` report writer
