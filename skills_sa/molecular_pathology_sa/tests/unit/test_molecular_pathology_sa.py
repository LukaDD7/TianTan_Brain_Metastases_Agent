"""
tests/unit/test_molecular_pathology_sa.py — Gate 7: Unit tests for molecular_pathology_sa.

Tests Pydantic validation of MolecularOutput and KDPVote without any LLM calls.
Also validates SKILL.md frontmatter and required body sections.

Run:
    PYTHONPATH=. pytest skills_sa/molecular_pathology_sa/tests/unit/ -v
"""

import sys
import os
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../../")))

from schemas.v6_expert_schemas import MolecularOutput, KDPVote


# ─────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────

def _valid_cited_claim(**overrides) -> dict:
    """Return a minimal valid CitedClaim dict for molecular pathology."""
    base = {
        "claim": "EGFR L858R 为敏感突变，对奥希替尼敏感 (OncoKB Level 1)",
        "citation": "[OncoKB: EGFR L858R]",
        "source_core_summary": "OncoKB Level 1: EGFR L858R → Osimertinib (Sensitivity)",
        "evidence_level": "Level 1",
        "claim_type": "gene_drug_response",
        "citation_type": "oncokb",
        "verification_method": "oncokb_api",
        "verification_evidence": "OncoKB API 返回 Level 1, Oncogenic, Osimertinib sensitivity",
        "verified": True,
        "source_agent": "molecular-pathology-specialist",
    }
    base.update(overrides)
    return base


def _valid_kdp_vote(kdp_id: str, chosen_option: str, **overrides) -> dict:
    base = {
        "kdp_id": kdp_id,
        "chosen_option": chosen_option,
        "confidence": 0.9,
        "evidence_level": "Level 1",
        "rationale_summary": f"Test rationale for {kdp_id}",
    }
    base.update(overrides)
    return base


def _valid_molecular_output(**overrides) -> dict:
    """Return a complete valid MolecularOutput dict."""
    base = {
        "reasoning": "EGFR L858R identified in lung adenocarcinoma (NSCLC). OncoKB query returned Level 1 evidence for osimertinib sensitivity. TP53 co-mutation is passenger variant. Core driver gene testing complete.",
        "oncokb_evidence_level": "Level 1",
        "variant_details": ["EGFR L858R", "TP53 mutation"],
        "further_testing_required": False,
        "testing_priority": "已完成核心驱动基因检测",
        "therapy_options": [
            {
                "drug_name": "osimertinib",
                "matched_biomarker": "EGFR L858R",
                "evidence_level": "Level 1",
                "indication": "NSCLC",
                "therapy_line": "first-line",
                "approval_status": "approved",
                "source": "OncoKB",
                "rationale": "OncoKB returned Level 1 sensitivity for EGFR L858R.",
            },
            {
                "drug_name": "erlotinib",
                "matched_biomarker": "EGFR L858R",
                "evidence_level": "Level 1",
                "indication": "NSCLC",
                "therapy_line": "first-line or later-line",
                "approval_status": "approved",
                "source": "OncoKB",
                "rationale": "Alternative EGFR TKI option surfaced by molecular evidence.",
            },
        ],
        "drug_safety_disclosures": [
            {
                "drug_name": "osimertinib",
                "label_source": "openFDA drug label",
                "boxed_warning": None,
                "key_adverse_reactions": ["diarrhea", "rash"],
                "warnings_precautions": ["ILD/pneumonitis", "QTc prolongation"],
                "monitoring_recommendations": ["pulmonary symptoms/ILD assessment", "ECG/QTc and electrolytes"],
            }
        ],
        "clinical_trial_options": [
            {
                "trial_id": "NCT00000000",
                "title": "Example EGFR-mutant NSCLC brain metastases trial",
                "phase": "PHASE2",
                "status": "RECRUITING",
                "matched_biomarker": "EGFR L858R",
                "intervention": "investigational EGFR inhibitor",
                "location_summary": "China; United States",
                "source": "ClinicalTrials.gov",
            }
        ],
        "molecular_citations": [_valid_cited_claim()],
        "local_rejected_alternatives": ["ALK fusion: FISH阴性，已排除"],
        "kdp_votes": [
            _valid_kdp_vote("molecular_testing_need", "Targeted_Panel"),
            _valid_kdp_vote(
                "systemic_therapy_class",
                "EGFR_TKI",
                evidence_level="Level 1",
                rationale_summary="EGFR L858R Level 1 → EGFR TKI indicated",
            ),
        ],
        "decision_confidence": 0.92,
    }
    base.update(overrides)
    return base


def _read_skill_md() -> str:
    skill_path = os.path.join(
        os.path.dirname(__file__), "../../SKILL.md"
    )
    with open(skill_path, "r", encoding="utf-8") as f:
        return f.read()


# ─────────────────────────────────────────────────────────────
# Test 1: MolecularOutput validates with real EGFR L858R values
# ─────────────────────────────────────────────────────────────

class TestMolecularOutputValid:

    def test_egfr_l858r_full_output(self):
        """MolecularOutput validates with real EGFR L858R / Level 1 values."""
        data = _valid_molecular_output()
        obj = MolecularOutput.model_validate(data)
        assert obj.oncokb_evidence_level == "Level 1"
        assert "EGFR L858R" in obj.variant_details
        assert obj.further_testing_required is False
        assert obj.testing_priority == "已完成核心驱动基因检测"

    def test_citation_fields_preserved(self):
        """All CitedClaim self-verification fields survive round-trip."""
        obj = MolecularOutput.model_validate(_valid_molecular_output())
        claim = obj.molecular_citations[0]
        assert claim.claim_type == "gene_drug_response"
        assert claim.citation_type == "oncokb"
        assert claim.verification_method == "oncokb_api"
        assert claim.verified is True
        assert claim.source_agent == "molecular-pathology-specialist"
        assert claim.evidence_level == "Level 1"

    def test_decision_confidence_within_bounds(self):
        obj = MolecularOutput.model_validate(_valid_molecular_output(decision_confidence=0.92))
        assert 0.0 <= obj.decision_confidence <= 1.0

    def test_null_oncokb_level_is_valid(self):
        """oncokb_evidence_level=None is valid when no biomarker found."""
        obj = MolecularOutput.model_validate(
            _valid_molecular_output(
                oncokb_evidence_level=None,
                variant_details=[],
                further_testing_required=True,
                decision_confidence=0.3,
            )
        )
        assert obj.oncokb_evidence_level is None
        assert obj.further_testing_required is True

    def test_model_dump_round_trip(self):
        data = _valid_molecular_output()
        obj1 = MolecularOutput.model_validate(data)
        obj2 = MolecularOutput.model_validate(obj1.model_dump())
        assert obj1.oncokb_evidence_level == obj2.oncokb_evidence_level
        assert obj1.variant_details == obj2.variant_details
        assert obj1.decision_confidence == obj2.decision_confidence

    def test_local_rejected_alternatives_is_list(self):
        obj = MolecularOutput.model_validate(_valid_molecular_output())
        assert isinstance(obj.local_rejected_alternatives, list)

    def test_kdp_votes_list_structure(self):
        obj = MolecularOutput.model_validate(_valid_molecular_output())
        assert isinstance(obj.kdp_votes, list)
        assert len(obj.kdp_votes) == 2

    def test_multiple_therapy_options_are_preserved(self):
        obj = MolecularOutput.model_validate(_valid_molecular_output())
        assert len(obj.therapy_options) >= 2
        assert {option.drug_name for option in obj.therapy_options} >= {"osimertinib", "erlotinib"}

    def test_drug_safety_disclosures_are_preserved(self):
        obj = MolecularOutput.model_validate(_valid_molecular_output())
        safety = obj.drug_safety_disclosures[0]
        assert safety.drug_name == "osimertinib"
        assert "ECG/QTc and electrolytes" in safety.monitoring_recommendations

    def test_clinical_trial_options_are_separate_from_standard_options(self):
        obj = MolecularOutput.model_validate(_valid_molecular_output())
        assert obj.clinical_trial_options[0].source == "ClinicalTrials.gov"
        assert obj.clinical_trial_options[0].status == "RECRUITING"


# ─────────────────────────────────────────────────────────────
# Test 2: KDPVote molecular_testing_need accepts valid options
# ─────────────────────────────────────────────────────────────

class TestKDPVoteMolecularTestingNeed:

    def test_targeted_panel_accepted(self):
        vote = KDPVote.model_validate(
            _valid_kdp_vote("molecular_testing_need", "Targeted_Panel")
        )
        assert vote.chosen_option == "Targeted_Panel"
        assert vote.kdp_id == "molecular_testing_need"

    def test_comprehensive_accepted(self):
        vote = KDPVote.model_validate(
            _valid_kdp_vote("molecular_testing_need", "Comprehensive")
        )
        assert vote.chosen_option == "Comprehensive"

    def test_none_accepted(self):
        """'None' is a valid option when no testing is needed."""
        vote = KDPVote.model_validate(
            _valid_kdp_vote("molecular_testing_need", "None")
        )
        assert vote.chosen_option == "None"

    def test_systemic_therapy_class_kdp(self):
        """systemic_therapy_class KDP vote with EGFR_TKI option."""
        vote = KDPVote.model_validate(
            _valid_kdp_vote("systemic_therapy_class", "EGFR_TKI")
        )
        assert vote.kdp_id == "systemic_therapy_class"
        assert vote.chosen_option == "EGFR_TKI"

    def test_confidence_range(self):
        """KDPVote confidence must be in [0, 1]."""
        vote = KDPVote.model_validate(
            _valid_kdp_vote("molecular_testing_need", "Targeted_Panel", confidence=0.85)
        )
        assert 0.0 <= vote.confidence <= 1.0

    def test_confidence_above_1_rejected(self):
        with pytest.raises(Exception):
            KDPVote.model_validate(
                _valid_kdp_vote("molecular_testing_need", "Targeted_Panel", confidence=1.5)
            )


# ─────────────────────────────────────────────────────────────
# Test 3: SKILL.md frontmatter parseable, has required fields
# ─────────────────────────────────────────────────────────────

class TestSKILLMdFrontmatter:

    def test_skill_md_exists(self):
        skill_path = os.path.join(os.path.dirname(__file__), "../../SKILL.md")
        assert os.path.isfile(skill_path), "SKILL.md must exist"

    def test_frontmatter_parseable(self):
        """SKILL.md frontmatter between --- delimiters must be valid YAML."""
        import yaml
        content = _read_skill_md()
        assert content.startswith("---"), "SKILL.md must start with YAML frontmatter ---"
        end_idx = content.index("---", 3)
        frontmatter_text = content[3:end_idx].strip()
        fm = yaml.safe_load(frontmatter_text)
        assert fm is not None, "Frontmatter YAML must not be empty"
        assert isinstance(fm, dict), "Frontmatter must parse to a dict"

    def test_frontmatter_has_name(self):
        import yaml
        content = _read_skill_md()
        end_idx = content.index("---", 3)
        fm = yaml.safe_load(content[3:end_idx].strip())
        assert "name" in fm, "Frontmatter must have 'name' field"
        assert fm["name"] == "molecular_pathology_sa"

    def test_frontmatter_has_description(self):
        import yaml
        content = _read_skill_md()
        end_idx = content.index("---", 3)
        fm = yaml.safe_load(content[3:end_idx].strip())
        assert "description" in fm, "Frontmatter must have 'description' field"
        assert len(fm["description"]) > 10

    def test_frontmatter_has_allowed_tools(self):
        import yaml
        content = _read_skill_md()
        end_idx = content.index("---", 3)
        fm = yaml.safe_load(content[3:end_idx].strip())
        assert "allowed_tools" in fm, "Frontmatter must have 'allowed_tools' field"
        assert isinstance(fm["allowed_tools"], list)
        assert "oncokb_query_skill" in fm["allowed_tools"]
        assert "drug_label_lookup_skill" in fm["allowed_tools"]
        assert "clinical_trials_search_skill" in fm["allowed_tools"]
        assert "pubmed_search_skill" in fm["allowed_tools"]


# ─────────────────────────────────────────────────────────────
# Test 4: SKILL.md body has required sections
# ─────────────────────────────────────────────────────────────

class TestSKILLMdBody:

    def test_body_has_latent_vs_deterministic(self):
        content = _read_skill_md()
        assert "Latent vs. Deterministic" in content, \
            "SKILL.md body must contain 'Latent vs. Deterministic' section"

    def test_body_has_core_mission(self):
        content = _read_skill_md()
        assert "核心职责" in content, \
            "SKILL.md body must contain '核心职责' section (from molecular_pathology_prompt.py)"

    def test_body_has_stay_in_lane(self):
        content = _read_skill_md()
        assert "航道限制" in content, \
            "SKILL.md body must contain '航道限制' section (from molecular_pathology_prompt.py)"

    def test_body_has_mandatory_workflow(self):
        content = _read_skill_md()
        assert "Mandatory Execution Protocol" in content, \
            "SKILL.md body must contain 'Mandatory Execution Protocol' section"

    def test_body_has_termination_rule(self):
        content = _read_skill_md()
        assert "终止协议" in content or "TERMINATION RULE" in content, \
            "SKILL.md body must contain termination protocol"

    def test_body_forbids_filesystem_guideline_drift(self):
        content = _read_skill_md()
        assert "read_file" in content
        assert "Do NOT read `NCCN_CNS.md`" in content
        assert "最多 1 次 `read_file`" not in content
        assert "grep -i" not in content
