# evidence_auditor_sa

## When to Use

Invoke `evidence_auditor_sa` always in Phase 2, immediately after `node_orchestrator_review` produces the draft MDT report. There is no conditional gate — every MDT session requires an evidence audit before the report is finalised. The SA receives the draft report and the original patient record, and returns an `AuditorOutput` with an `egr_score`. If `egr_score < 0.85` or `support_consistency_rate < 0.85` or a fabricated citation is found, `audit_passed = False` and the report must be revised before finalisation.

## Contract Summary

**Input** (`AuditInput` from `contracts/input.py`):
- `final_report_text: str` — draft MDT report from `node_orchestrator_review`
- `patient_input: str` — raw patient record (clinical ground truth)

**Output** (`AuditorOutput` from `schemas/v6_expert_schemas.py`):
- `reasoning: str` — audit logic and EGR threshold evaluation chain
- `evidence_grounding_rate: float` — EGR score in [0, 1]; threshold ≥ 0.85
- `support_consistency_rate: float` — SCR in [0, 1]; threshold ≥ 0.85
- `audit_findings: List[AuditFinding]` — per-claim audit results
- `pass_threshold: bool` — True iff EGR ≥ 0.85 AND SCR ≥ 0.85 AND no fabricated citations
- `revision_suggestions: str` — natural language guidance for failing claims

Each `AuditFinding` contains:
- `claim: str`, `citation: str`
- `physical_traceability: bool` — does the cited source physically exist?
- `support_consistency: bool` — does the source actually support the claim?
- `ebm_level_correctness: bool` — is the EBM level label accurate?
- `audit_comments: str` — explanation if any field is False

The current evidence-handoff active-claim transport (`RawAuditFinding`) additionally returns:
- `revision_action`: `preserve` for direct support; otherwise `replace` or `withdraw`
- `revision_claim`: for `replace` only, the complete atomic wording directly supported by the same source (maximum 1600 characters); otherwise null

## EGR Formula

```
egr_score = verified_citations / total_sampled_claims
```

- `verified_citations`: claims where `physical_traceability=True` AND `support_consistency=True`.
- `total_sampled_claims`: all claims evaluated in the audit pass.
- **Threshold**: `egr_score >= 0.85` required. Enforced deterministically in `node_evidence_audit` via `EGR_THRESHOLD = 0.85`.

## Sampling Protocol

| Claim Type | Audit Mode |
|---|---|
| `verified=True`, `verification_method=pubmed_pmid_check` | Skip (SA already verified) |
| `verified=True`, `verification_method=oncokb_api` | Skip (SA already verified) |
| `verified=True`, `verification_method=local_grep` | Spot-check with grep |
| `verified=True`, `verification_method=vlm_dual_track` | Spot-check 1–2 |
| `verified=False` | Full triple-audit (Steps 1+2+3) |
| Random sample of `verified=True` | 10–20% full audit; expand if problems found |

## Example

```python
from schemas.v6_expert_schemas import AuditorOutput, AuditFinding

result = AuditorOutput.model_validate({
    "reasoning": "Sampled 4 claims. PMID 12345678 verified. PMID 99999999 not found.",
    "evidence_grounding_rate": 0.75,
    "support_consistency_rate": 0.80,
    "audit_findings": [{
        "claim": "奥希替尼对T790M阴性患者PFS>10月 [PMID: 99999999]",
        "citation": "[PubMed: PMID 99999999]",
        "physical_traceability": False,
        "support_consistency": False,
        "ebm_level_correctness": True,
        "audit_comments": "PMID 99999999 does not exist in PubMed. Citation appears fabricated.",
    }],
    "pass_threshold": False,
    "revision_suggestions": "删除引用 PMID 99999999 并重新检索支持T790M阴性疗效的高等级证据。",
})
assert result.pass_threshold == False
assert result.evidence_grounding_rate < 0.85
```

## Known Limits

- Cannot verify citations that require institutional access to paywalled journals — these are marked `physical_traceability: False` with a note.
- Does NOT generate new clinical recommendations or modify MDT decisions.
- Maximum 50 tool calls per audit; very large reports (>20 citations) may exceed budget, resulting in partial audit with remaining claims marked `verified: false`.
- `analyze_image` is limited to 3 calls; visual evidence claims beyond this limit are marked as not fully verified.
- The auditor does NOT re-run full OncoKB queries for molecular claims already verified by molecular_pathology_sa — it trusts `verified=True` with `verification_method=oncokb_api` claims, subject to the 10–20% spot-check.

## Test Evidence

```
# Run after implementation:
PYTHONPATH=. pytest skills_sa/evidence_auditor_sa/tests/ -v
```

See `tests/unit/test_evidence_auditor_sa.py` for schema validation and threshold logic tests.
See `tests/integration/test_evidence_auditor_sa_e2e.py` for live LLM tests (requires ANTHROPIC_API_KEY).

## Test Evidence

```
.............................                                            [100%]
29 passed in 0.06s
```
