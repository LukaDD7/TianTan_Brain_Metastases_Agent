"""
contracts/output.py — Output contract for the Primary Oncology SA.

Re-exports PrimaryOncologyOutput from schemas.v6_expert_schemas as the
canonical output type for this SA.  Import from here (not directly from
schemas) so that the SA's contract has a single explicit point of reference.

Field reference (v7.0):

    reasoning: str
        Mandatory first field. Chain-of-thought summary covering:
        treatment history review, NCCN guideline lookup result, mutation
        status interpretation, and CNS penetrance evaluation.  Must be
        populated before all other fields.

    primary_tumor_type: str
        NSCLC / SCLC / Breast / Melanoma / Colorectal / Unknown / etc.
        Use "Unknown" to trigger the MDT biopsy/CUP pathway.

    histology: Optional[str]
        Adenocarcinoma / Squamous / etc. May be None if not available.

    systemic_control_status: Literal["controlled", "stable", "progressive", "unknown"]
        Status of extracranial disease.

    kps_score: int
        Karnofsky Performance Status (0–100).

    has_targetable_mutation: bool
        True if a mutation with a high-penetrance targeted therapy exists
        (e.g. EGFR exon 19 del / L858R, ALK fusion, BRAF V600E).

    cns_penetrance_level: Literal["high", "medium", "low", "none"]
        BBB penetrance of the recommended systemic drug.
        Must be sourced from cns_drug_db_skill; never inferred from memory.

    recommended_systemic_drug: Optional[str]
        Full drug name and dose regimen (e.g. "Osimertinib 80 mg QD").

    candidate_drug_list: List[CandidateDrug]
        Audit list of patient-specific systemic drugs/regimens that justified
        drug-specific CNS, label, PubMed, or trial lookup. Each entry records
        source_type, source_detail, and intended_use. This list may include
        current drugs, rejected/comparator drugs, and guideline/OncoKB options;
        it is not necessarily the final recommendation.

    treatment_line: int
        Number of completed prior therapy lines.  The *next* recommended
        line is described in recommended_systemic_drug, not this field.

    oncology_citations: List[CitedClaim]
        Physical citations for every factual claim.  Each must include
        verified=True when the SA confirmed the PMID/OncoKB ID via tool call.
        source_agent must be "primary-oncology-specialist" on every entry.

    local_rejected_alternatives: List[str]
        Alternative systemic regimens that were considered and rejected,
        with one-sentence rationale per entry.

    kdp_votes: List[KDPVote]
        KDP votes from the oncology perspective.  Primary oncology mainly
        votes on: systemic_therapy_class, treatment_urgency,
        molecular_testing_need, local_therapy_modality (systemic view).

    decision_confidence: float (0.0–1.0, default 0.75)
        Overall confidence in the systemic therapy recommendation.
        High when: targetable mutation confirmed + Level 1 evidence available.
        Low when: primary tumor unknown, no targetable mutation, evidence sparse.
"""

# Re-export as the canonical output type for this SA.
from schemas.v6_expert_schemas import PrimaryOncologyOutput  # noqa: F401

__all__ = ["PrimaryOncologyOutput"]
