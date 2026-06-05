"""Guideline corpus catalog.

Known practice guidelines carry explicit metadata. Additional Markdown files
under the guideline directory are auto-discovered as review-tier corpora so
new local sources are visible to agents without a code change.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Literal

Tier = Literal["practice", "review"]


@dataclass(frozen=True)
class CorpusEntry:
    corpus_id: str
    path: Path
    tier: Tier
    tumor_scope: tuple[str, ...]


# Repository root — three parents up from this file:
#   scripts/corpus_catalog.py -> clinical_evidence_retrieval -> skills -> repo
_REPO_ROOT = Path(__file__).resolve().parents[3]
_SANDBOX = _REPO_ROOT / "workspace" / "sandbox"
_GUIDELINES = _SANDBOX / "Guidelines"


def _gpath(stem: str, nested: bool = True) -> Path:
    """Resolve a guideline .md path. Most are nested in a like-named subdir."""
    if nested:
        return _GUIDELINES / stem / f"{stem}.md"
    return _GUIDELINES / f"{stem}.md"


# Manually-tagged corpus catalog. NCCN/ESMO/ASCO-SNO/ASTRO -> practice.
# Everything else under Guidelines/ -> review.
_RAW_CATALOG: tuple[CorpusEntry, ...] = (
    # --- Practice tier ---------------------------------------------------
    CorpusEntry(
        corpus_id="nccn_cns",
        path=_SANDBOX / "NCCN_CNS.md",
        tier="practice",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="nccn_cns_full",
        path=_gpath("NCCN_Clinical_Practice_Guidelines_in_Oncology_Central_Nervous_System_Cancers"),
        tier="practice",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="eano_esmo_bm",
        path=_gpath(
            "EANOeESMO_Clinical_Practice_Guidelines_for_diagnosis_treatment_and_follow_up_of_patients_with_brain_metastasis_from_solid_tumours"
        ),
        tier="practice",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="asco_sno_astro_bm",
        path=_gpath("ASCO_SNO_ASTRO_Brain_Metastases"),
        tier="practice",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="esmo_nsclc_oncogene",
        path=_gpath(
            "Oncogene-addicted_metastatic_non-small-cell_lung_cancer_ESMO_Clinical_Practice_Guideline_for_diagnosis,_treatment_and_follow-up"
        ),
        tier="practice",
        tumor_scope=("nsclc_oncogene",),
    ),
    CorpusEntry(
        corpus_id="esmo_nsclc_non_og",
        path=_gpath("Non-Oncogene-Addicted_Metastatic_Non-Small-Cell_Lung_Cancer_ESMO_Clinical_Practice_Guideline_"),
        tier="practice",
        tumor_scope=("nsclc_non_og",),
    ),
    CorpusEntry(
        corpus_id="esmo_melanoma",
        path=_GUIDELINES / "Cutaneous melanoma ESMO Clinical Practice Guideline for diagnosis, treatment and follow-up.md",
        tier="practice",
        tumor_scope=("melanoma",),
    ),
    CorpusEntry(
        corpus_id="esmo_breast",
        path=_gpath(
            "ESMO_Clinical_Practice_Guideline_for_the_diagnosis,_staging_and_treatment_of_patients_with_metastatic_breast_cancer"
        ),
        tier="practice",
        tumor_scope=("breast",),
    ),
    CorpusEntry(
        corpus_id="esmo_colorectal",
        path=_GUIDELINES / "Metastatic colorectal cancer ESMO Clinical Practice Guideline for diagnosis, treatment and follow-up.md",
        tier="practice",
        tumor_scope=("colorectal",),
    ),
    CorpusEntry(
        corpus_id="esmo_ovarian_new_relapsed",
        path=_GUIDELINES
        / "Newly diagnosed and relapsed epithelial ovarian cancer ESMO Clinical Practice Guideline for diagnosis, treatment and follow-up.md",
        tier="practice",
        tumor_scope=("ovarian",),
    ),
    CorpusEntry(
        corpus_id="esmo_gastric_pan_asian",
        path=_GUIDELINES
        / "Pan-Asian adapted ESMO Clinical Practice Guidelines for the diagnosis, treatment and follow-up of patients with gastric cancer.md",
        tier="practice",
        tumor_scope=("gastric",),
    ),
    CorpusEntry(
        corpus_id="srs_society_pediatric",
        path=_gpath(
            "Pediatric_cranial_stereotactic_radiosurgery_Meta-analysis_and_international_stereotactic_radiosurgery_society_practice_guidelines"
        ),
        tier="practice",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="cns_systematic_review_guideline",
        path=_gpath("congress_of_neurological_surgeons_systematic.2"),
        tier="practice",
        tumor_scope=("cns_general",),
    ),
    # --- Review tier -----------------------------------------------------
    CorpusEntry(
        corpus_id="review_ovarian_advanced_metastatic",
        path=_GUIDELINES
        / "Expert consensus Profiling and management of advanced or metastatic epithelial ovarian cancer.md",
        tier="review",
        tumor_scope=("ovarian",),
    ),
    CorpusEntry(
        corpus_id="review_brain_mets_generic",
        path=_gpath("Brain_metastasis"),
        tier="review",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="review_breast_bcbm",
        path=_gpath("Breast_Cancer_Brain_Metastasis_A_Comprehensive_Review"),
        tier="review",
        tumor_scope=("breast", "cns_general"),
    ),
    CorpusEntry(
        corpus_id="review_colorectal_bm",
        path=_gpath(
            "Brain_Metastases_from_Colorectal_Cancer_A_Systematic_Review_of_the_Literature_and_Meta-Analysis_to_Establish_a_Guideline_for_Daily_Treatment"
        ),
        tier="review",
        tumor_scope=("colorectal", "cns_general"),
    ),
    CorpusEntry(
        corpus_id="review_current_multidisciplinary",
        path=_gpath("Current_Multidisciplinary_Management_of_Brain_Metastases"),
        tier="review",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="review_immunotherapy_bm",
        path=_gpath(
            "Immunotherapy_revolutionizing_brain_metastatic_cancer_treatment_personalized_strategies_for_transformative_outcomes"
        ),
        tier="review",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="review_neurosurg_multi_bm",
        path=_gpath(
            "Neurosurgical_resection_of_multiple_brain_metastases_outcomes,_complications,_and_survival_rates_in_a_retrospective_analysis"
        ),
        tier="review",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="review_radiation_bm",
        path=_gpath("Radiation_Therapy_for_Brain_Metastases"),
        tier="review",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="review_srs_vs_wbrt",
        path=_gpath(
            "Stereotactic_radiosurgery_versus_whole-brain_radiotherapy_for_intracranial_metastases_A_systematic_review_and_meta-analysis"
        ),
        tier="review",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="review_surg_resect_multi",
        path=_gpath(
            "Surgical_resection_for_multiple_brain_metastases_a_systematic_review_and_meta-analysis_of_functional_and_survival_outcomes"
        ),
        tier="review",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="review_surg_volume_reduction",
        path=_gpath(
            "Surgical_tumor_volume_reduction_in_patients_with_brain_metastases_A_systematic_review_and_meta-analysis"
        ),
        tier="review",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="review_systemic_breakthroughs",
        path=_gpath("Systemic_therapy_breakthroughs_in_the_management_of_brain_metastases_A_"),
        tier="review",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="review_treatment_options",
        path=_gpath("Treatment_Options_for_Brain_Metastases"),
        tier="review",
        tumor_scope=("cns_general",),
    ),
    CorpusEntry(
        corpus_id="review_update_bm_mgmt",
        path=_gpath("Update_on_the_Management_of_Brain_Metastasis"),
        tier="review",
        tumor_scope=("cns_general",),
    ),
)


# Final catalog as dict keyed by corpus_id, filtered to entries whose .md file
# actually exists on disk. Missing manually-declared files are logged out via
# the `MISSING` list.
CORPUS: dict[str, CorpusEntry] = {}
MISSING: list[CorpusEntry] = []
_CATALOGUED_PATHS: set[Path] = set()
for _entry in _RAW_CATALOG:
    if _entry.path.is_file():
        CORPUS[_entry.corpus_id] = _entry
        _CATALOGUED_PATHS.add(_entry.path.resolve())
    else:
        MISSING.append(_entry)


def _slugify_corpus_id(path: Path) -> str:
    stem = re.sub(r"[^a-zA-Z0-9]+", "_", path.stem.lower()).strip("_")
    return f"auto_{stem[:80]}" or "auto_guideline"


def _unique_corpus_id(base: str) -> str:
    if base not in CORPUS:
        return base
    idx = 2
    while f"{base}_{idx}" in CORPUS:
        idx += 1
    return f"{base}_{idx}"


if _GUIDELINES.exists():
    for _path in sorted(_GUIDELINES.rglob("*.md")):
        resolved = _path.resolve()
        if resolved in _CATALOGUED_PATHS:
            continue
        _corpus_id = _unique_corpus_id(_slugify_corpus_id(_path))
        CORPUS[_corpus_id] = CorpusEntry(
            corpus_id=_corpus_id,
            path=_path,
            tier="review",
            tumor_scope=("auto_discovered",),
        )


def by_scope(tumor_context: str) -> list[CorpusEntry]:
    """Return corpora whose tumor_scope contains `tumor_context`."""
    return [e for e in CORPUS.values() if tumor_context in e.tumor_scope]


def by_tier(entries: list[CorpusEntry], tier: Tier) -> list[CorpusEntry]:
    return [e for e in entries if e.tier == tier]
