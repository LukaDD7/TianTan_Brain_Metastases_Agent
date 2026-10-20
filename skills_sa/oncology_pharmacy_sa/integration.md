# Runtime registration and exact integration points

- core/sa_configs.py registers oncology-pharmacy-specialist with its own Fat
  Skill, OncologyPharmacyOutput, scoped evidence tools, scalar label adapter
  and run-local receipt reader. No generic host filesystem backend is attached.
- schemas/pharmacy.py defines the versioned review, fact checks, obligations,
  workflow validation and independently authored clinical findings.
- core/v9_orchestrator_graph.py adds node_pharmacy_review and
  node_workflow_validation after clinical completion when the new flag is on;
  node_prepare_quality_repair feeds the existing bounded specialist revision
  path. V3 source bundles are copied independently and rendered without new
  clinical judgments. Readers distinguish final payloads 1/2/3 explicitly.
- core/v9_state.py appends evidence_receipts through operator.add; review hash
  and workflow_validation are single-writer snapshots. No dict uses list addition.
- core/evidence_receipts.py captures actual execution; evidence_policy binds
  policy and receipt store across tool worker threads. Verifier replay can use
  the run-owned immutable result instead of repeating external network requests.
- node_gate_3 always executes Python safety checks and merges semantic findings.
- core/structured_revision.py requires a newly accepted structured output on
  specialist revision, excluding cached outputs and failed Output tool calls.
  Missing evidence and metadata-only lookups cannot count as fulfilled evidence
  obligations. Report-owned clinical findings use the bounded report repair path.
- formatter renders the pharmacy review and validation separately. Legacy
  clinical payloads remain legible and old sessions cannot silently resume with
  a different contract/evidence context.

No deployment/commit is implied by registration. This is the implemented
parent diff; code and tests are the executable interface references.
