"""All label-reading SAs must teach the section-coverage binding contract.

Commit f5db353 added the label-section coverage gate
(`read_remaining_section_before_citing_label_section`) in
skills/evidence_reliability/scripts/binding.py, but only the pharmacy SA's
SKILL.md taught the read-the-whole-cited-section SOP. Case21 rerun
(mdt_session_f865a8a1) showed primary-oncology citing 13456/16572/7897/8048
char sections from single 6000-char windows — the SA had no instruction to
continue reading, so the gate bounced claims the SA did not know how to
repair. This test pins the SOP in every SA skill that documents
fetch_evidence_receipt label sections, so the recovery path is discoverable
at the point of failure.
"""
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
    "被引用章节必须读完",
    "read_remaining_section_before_citing_label_section",
    "continuation_offset为null",
    ">24000",
)


def test_every_label_reading_sa_skill_teaches_the_section_coverage_contract():
    for relative_path in SA_SKILLS_WITH_LABEL_READS:
        text = (PROJECT_ROOT / relative_path).read_text(encoding="utf-8")
        for marker in REQUIRED_MARKERS:
            assert marker in text, (
                f"{relative_path} is missing the section-coverage SOP marker "
                f"'{marker}': an SA reading label sections must be told to "
                "continue reading until continuation_offset is null before "
                "citing the whole section, and that >24000-char sections keep "
                "windowed citations."
            )
