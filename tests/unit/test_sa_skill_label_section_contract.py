"""Label-reading SAs must distinguish window citations from whole-section claims."""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Every SA skill that documents label-section reads via fetch_evidence_receipt.
SA_SKILLS_WITH_LABEL_READS = [
    "skills_sa/oncology_pharmacy_sa/SKILL.md",
    "skills_sa/primary_oncology_sa/SKILL.md",
    # Gate-active runs (pharmacy_review_v1 -> systemic_contract_v2) load the
    # v2 prompt instead of the legacy file (core/sa_configs.py:395-397), so the
    # SOP must live in both variants or po_e-style gate bounces recur there.
    "skills_sa/primary_oncology_sa/v2/SKILL.md",
    "skills_sa/molecular_pathology_sa/SKILL.md",
    "skills_sa/neurosurgery_sa/SKILL.md",
    "skills_sa/imaging_sa/SKILL.md",
    "skills_sa/radiation_sa/SKILL.md",
    "skills_sa/evidence_auditor_sa/SKILL.md",
]

REQUIRED_MARKERS = (
    "具体窗口结论可直接引用",
    "整节性结论必须读完",
    "continuation_offset为null",
    "不反复重读旧窗口",
)


def test_every_label_reading_sa_skill_teaches_the_section_coverage_contract():
    for relative_path in SA_SKILLS_WITH_LABEL_READS:
        text = (PROJECT_ROOT / relative_path).read_text(encoding="utf-8")
        for marker in REQUIRED_MARKERS:
            assert marker in text, (
                f"{relative_path} is missing the section-coverage SOP marker "
                f"'{marker}': an SA reading label sections must be told to "
                "cite exact windows without paging, continue only for "
                "whole-section claims, and avoid rereading old windows."
            )
