"""
tests/unit/test_primary_oncology_sa.py

Unit tests for the Primary Oncology SA contracts and SKILL.md structure.
No LLM calls, no mocks — tests run against real Pydantic schema validation
and the actual SKILL.md file on disk.
"""

import os
import sys
from pathlib import Path

# Allow imports from the project root without installing the package.
sys.path.insert(
    0,
    os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../../")),
)

import pytest
import yaml
from pydantic import ValidationError

from schemas.v6_expert_schemas import PrimaryOncologyOutput, KDPVote, CitedClaim

# Path to the SKILL.md for this SA (two levels up from tests/unit/)
_SKILL_MD_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../../SKILL.md")
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _minimal_cited_claim(**overrides) -> dict:
    """Return a minimal valid CitedClaim dict."""
    base = {
        "claim": "Osimertinib has high CNS penetrance with CSF/plasma ratio ~0.25",
        "citation": "[PubMed: PMID 28885881]",
        "source_core_summary": "Osimertinib CSF/plasma ratio 0.25 indicates high CNS penetrance",
        "evidence_level": "Level 1",
        "claim_type": "epidemiology_data",
        "citation_type": "pubmed",
        "verified": True,
        "verification_method": "pubmed_pmid_check",
        "verification_evidence": "PMID 28885881 confirmed",
        "source_agent": "primary-oncology-specialist",
    }
    base.update(overrides)
    return base


def _minimal_kdp_vote(**overrides) -> dict:
    """Return a minimal valid KDPVote dict."""
    base = {
        "kdp_id": "systemic_therapy_class",
        "chosen_option": "Targeted_TKI",
        "confidence": 0.92,
        "evidence_level": "Level 1",
        "rationale_summary": "EGFR L858R mutation confirmed; osimertinib 3rd-gen TKI preferred",
    }
    base.update(overrides)
    return base


def _valid_primary_oncology_output(**overrides) -> dict:
    """Return a valid PrimaryOncologyOutput dict with realistic field values."""
    base = {
        "reasoning": (
            "Patient presents with NSCLC adenocarcinoma and EGFR L858R mutation. "
            "NCCN CNS guideline (brain-mets-a section) recommends osimertinib for "
            "EGFR-mutant NSCLC with brain metastases. cns_drug_db_skill returned "
            "penetrance_rate=0.25, bbb_classification=High. Treatment line 1 "
            "(no prior systemic therapy). Decision: osimertinib 80 mg QD."
        ),
        "primary_tumor_type": "NSCLC",
        "histology": "Adenocarcinoma",
        "systemic_control_status": "stable",
        "kps_score": 80,
        "has_targetable_mutation": True,
        "cns_penetrance_level": "high",
        "recommended_systemic_drug": "Osimertinib 80mg QD",
        "treatment_line": 1,
        "oncology_citations": [_minimal_cited_claim()],
        "local_rejected_alternatives": [
            "Erlotinib — 1st-gen EGFR TKI, poor CNS penetrance compared to osimertinib"
        ],
        "kdp_votes": [_minimal_kdp_vote()],
        "decision_confidence": 0.93,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Test 1: PrimaryOncologyOutput validates with real field values
# ---------------------------------------------------------------------------

class TestPrimaryOncologyOutputValidation:

    def test_valid_nsclc_egfr_case_passes_validation(self):
        """Full realistic NSCLC/EGFR case should validate without error."""
        output = PrimaryOncologyOutput(**_valid_primary_oncology_output())
        assert output.primary_tumor_type == "NSCLC"
        assert output.histology == "Adenocarcinoma"
        assert output.has_targetable_mutation is True
        assert output.cns_penetrance_level == "high"
        assert output.recommended_systemic_drug == "Osimertinib 80mg QD"
        assert output.treatment_line == 1
        assert output.decision_confidence == pytest.approx(0.93)

    def test_systemic_control_status_valid_literals(self):
        """Each valid systemic_control_status literal should pass."""
        for status in ("controlled", "stable", "progressive", "unknown"):
            out = PrimaryOncologyOutput(**_valid_primary_oncology_output(
                systemic_control_status=status
            ))
            assert out.systemic_control_status == status

    def test_systemic_control_status_invalid_rejected(self):
        """An invalid systemic_control_status should raise ValidationError."""
        with pytest.raises(ValidationError):
            PrimaryOncologyOutput(**_valid_primary_oncology_output(
                systemic_control_status="remission"
            ))

    def test_cns_penetrance_level_valid_literals(self):
        """Each valid cns_penetrance_level should pass."""
        for level in ("high", "medium", "low", "none"):
            out = PrimaryOncologyOutput(**_valid_primary_oncology_output(
                cns_penetrance_level=level
            ))
            assert out.cns_penetrance_level == level

    def test_cns_penetrance_level_invalid_rejected(self):
        with pytest.raises(ValidationError):
            PrimaryOncologyOutput(**_valid_primary_oncology_output(
                cns_penetrance_level="minimal"
            ))

    def test_unknown_primary_tumor_type_is_valid(self):
        """Unknown primary tumor type must be accepted (triggers CUP pathway)."""
        out = PrimaryOncologyOutput(**_valid_primary_oncology_output(
            primary_tumor_type="Unknown",
            has_targetable_mutation=False,
            cns_penetrance_level="none",
            recommended_systemic_drug=None,
        ))
        assert out.primary_tumor_type == "Unknown"

    def test_decision_confidence_clamped_range(self):
        """decision_confidence must be between 0.0 and 1.0."""
        with pytest.raises(ValidationError):
            PrimaryOncologyOutput(**_valid_primary_oncology_output(
                decision_confidence=1.1
            ))
        with pytest.raises(ValidationError):
            PrimaryOncologyOutput(**_valid_primary_oncology_output(
                decision_confidence=-0.1
            ))

    def test_treatment_line_zero_is_valid(self):
        """treatment_line=0 is valid (no prior systemic therapy)."""
        out = PrimaryOncologyOutput(**_valid_primary_oncology_output(treatment_line=0))
        assert out.treatment_line == 0

    def test_treatment_line_can_be_null_when_history_is_ambiguous(self):
        """Complex therapy histories must be representable without forcing a false line count."""
        out = PrimaryOncologyOutput(**_valid_primary_oncology_output(
            treatment_line=None,
            treatment_line_certainty="ambiguous",
            treatment_line_summary=(
                "Multiple prior regimens and interruptions are documented, but progression "
                "events and maintenance/rechallenge boundaries are not clear."
            ),
        ))
        assert out.treatment_line is None
        assert out.treatment_line_certainty == "ambiguous"
        assert "Multiple prior regimens" in out.treatment_line_summary

    def test_kps_score_can_be_null_when_not_stated(self):
        """KPS should remain unknown unless explicitly stated or directly convertible."""
        out = PrimaryOncologyOutput(**_valid_primary_oncology_output(kps_score=None))
        assert out.kps_score is None

    def test_empty_kdp_votes_and_citations_are_valid(self):
        """The SA may return empty lists (e.g., insufficient data case)."""
        out = PrimaryOncologyOutput(**_valid_primary_oncology_output(
            kdp_votes=[],
            oncology_citations=[],
            local_rejected_alternatives=[],
        ))
        assert out.kdp_votes == []
        assert out.oncology_citations == []

    def test_model_dump_round_trip(self):
        """model_dump() output should re-instantiate identically."""
        original = PrimaryOncologyOutput(**_valid_primary_oncology_output())
        dumped = original.model_dump()
        restored = PrimaryOncologyOutput(**dumped)
        assert restored.primary_tumor_type == original.primary_tumor_type
        assert restored.recommended_systemic_drug == original.recommended_systemic_drug
        assert restored.decision_confidence == original.decision_confidence


# ---------------------------------------------------------------------------
# Test 2: KDPVote field validation
# ---------------------------------------------------------------------------

class TestKDPVoteValidation:

    def test_systemic_therapy_class_targeted_tki_accepted(self):
        """KDPVote with systemic_therapy_class / Targeted_TKI should validate."""
        vote = KDPVote(**_minimal_kdp_vote(
            kdp_id="systemic_therapy_class",
            chosen_option="Targeted_TKI",
        ))
        assert vote.kdp_id == "systemic_therapy_class"
        assert vote.chosen_option == "Targeted_TKI"

    def test_systemic_therapy_class_chemotherapy_accepted(self):
        vote = KDPVote(**_minimal_kdp_vote(
            kdp_id="systemic_therapy_class",
            chosen_option="Chemotherapy",
        ))
        assert vote.chosen_option == "Chemotherapy"

    def test_systemic_therapy_class_immunotherapy_accepted(self):
        vote = KDPVote(**_minimal_kdp_vote(
            kdp_id="systemic_therapy_class",
            chosen_option="Immunotherapy",
        ))
        assert vote.chosen_option == "Immunotherapy"

    def test_all_standard_kdp_ids_accepted(self):
        """All five standard KDP IDs must be accepted by KDPVote."""
        standard_kdp_ids = [
            "local_therapy_modality",
            "surgery_indication",
            "systemic_therapy_class",
            "treatment_urgency",
            "molecular_testing_need",
        ]
        for kdp_id in standard_kdp_ids:
            vote = KDPVote(**_minimal_kdp_vote(kdp_id=kdp_id, chosen_option="SomeOption"))
            assert vote.kdp_id == kdp_id

    def test_kdp_confidence_out_of_range_rejected(self):
        """Confidence outside [0, 1] must be rejected."""
        with pytest.raises(ValidationError):
            KDPVote(**_minimal_kdp_vote(confidence=1.5))
        with pytest.raises(ValidationError):
            KDPVote(**_minimal_kdp_vote(confidence=-0.1))

    def test_kdp_evidence_level_valid_literals(self):
        for level in ("Level 1", "Level 2", "Level 3", "Level 4"):
            vote = KDPVote(**_minimal_kdp_vote(evidence_level=level))
            assert vote.evidence_level == level

    def test_kdp_evidence_level_invalid_rejected(self):
        with pytest.raises(ValidationError):
            KDPVote(**_minimal_kdp_vote(evidence_level="Level 5"))

    def test_multiple_kdp_votes_in_output(self):
        """PrimaryOncologyOutput should accept multiple KDP votes."""
        votes = [
            _minimal_kdp_vote(kdp_id="systemic_therapy_class", chosen_option="Targeted_TKI"),
            _minimal_kdp_vote(kdp_id="treatment_urgency", chosen_option="Elective"),
            _minimal_kdp_vote(kdp_id="molecular_testing_need", chosen_option="Not_Required"),
        ]
        out = PrimaryOncologyOutput(**_valid_primary_oncology_output(kdp_votes=votes))
        assert len(out.kdp_votes) == 3
        assert out.kdp_votes[0].kdp_id == "systemic_therapy_class"


# ---------------------------------------------------------------------------
# Test 3: SKILL.md frontmatter is valid YAML with required keys
# ---------------------------------------------------------------------------

class TestSKILLMDFrontmatter:

    @pytest.fixture(scope="class")
    def skill_md_content(self):
        assert os.path.exists(_SKILL_MD_PATH), f"SKILL.md not found at {_SKILL_MD_PATH}"
        with open(_SKILL_MD_PATH, "r", encoding="utf-8") as fh:
            return fh.read()

    @pytest.fixture(scope="class")
    def frontmatter(self, skill_md_content):
        """Parse the YAML frontmatter block between the first two '---' delimiters."""
        lines = skill_md_content.splitlines()
        assert lines[0].strip() == "---", "SKILL.md must start with '---' frontmatter delimiter"
        end_idx = None
        for i, line in enumerate(lines[1:], start=1):
            if line.strip() == "---":
                end_idx = i
                break
        assert end_idx is not None, "SKILL.md frontmatter is not closed with '---'"
        yaml_text = "\n".join(lines[1:end_idx])
        return yaml.safe_load(yaml_text)

    def test_frontmatter_has_name_key(self, frontmatter):
        assert "name" in frontmatter, "SKILL.md frontmatter must have 'name' key"

    def test_frontmatter_name_is_primary_oncology_sa(self, frontmatter):
        assert frontmatter["name"] == "primary_oncology_sa"

    def test_frontmatter_has_description_key(self, frontmatter):
        assert "description" in frontmatter, "SKILL.md frontmatter must have 'description' key"

    def test_frontmatter_description_is_non_empty(self, frontmatter):
        assert isinstance(frontmatter["description"], str)
        assert len(frontmatter["description"]) > 10

    def test_frontmatter_has_allowed_tools_key(self, frontmatter):
        assert "allowed_tools" in frontmatter, "SKILL.md frontmatter must have 'allowed_tools' key"

    def test_frontmatter_allowed_tools_is_list(self, frontmatter):
        assert isinstance(frontmatter["allowed_tools"], list)

    def test_frontmatter_allowed_tools_contains_expected_skills(self, frontmatter):
        tools = frontmatter["allowed_tools"]
        assert "cns_drug_db_skill" in tools
        assert "oncokb_query_skill" in tools
        assert "pubmed_fetch_pmids_skill" in tools
        assert "pubmed_search_skill" in tools


# ---------------------------------------------------------------------------
# Test 4: SKILL.md body has required sections
# ---------------------------------------------------------------------------

class TestSKILLMDBody:

    @pytest.fixture(scope="class")
    def skill_md_body(self):
        assert os.path.exists(_SKILL_MD_PATH), f"SKILL.md not found at {_SKILL_MD_PATH}"
        with open(_SKILL_MD_PATH, "r", encoding="utf-8") as fh:
            return fh.read()

    def test_body_has_latent_vs_deterministic_section(self, skill_md_body):
        assert "Latent vs. Deterministic" in skill_md_body, (
            "SKILL.md body must contain a 'Latent vs. Deterministic' section"
        )

    def test_body_has_core_mission_section(self, skill_md_body):
        assert "核心职责" in skill_md_body, (
            "SKILL.md body must contain the '核心职责' section from the system prompt"
        )

    def test_body_has_stay_in_lane_section(self, skill_md_body):
        assert "航道限制" in skill_md_body, (
            "SKILL.md body must contain the '航道限制' section from the system prompt"
        )

    def test_body_has_guideline_first_section(self, skill_md_body):
        assert "指南优先协议" in skill_md_body, (
            "SKILL.md body must contain the '指南优先协议' section"
        )

    def test_body_has_skill_usage_section(self, skill_md_body):
        assert "Mandatory Execution Protocol" in skill_md_body, (
            "SKILL.md body must contain the 'Mandatory Execution Protocol' section"
        )

    def test_body_has_efficiency_constraints_section(self, skill_md_body):
        assert "效率约束" in skill_md_body, (
            "SKILL.md body must contain the '效率约束' section"
        )

    def test_body_has_pubmed_fallback_section(self, skill_md_body):
        assert "PubMed 搜索回退策略" in skill_md_body, (
            "SKILL.md body must contain the 'PubMed 搜索回退策略' section"
        )

    def test_body_mentions_forbidden_tools(self, skill_md_body):
        """The body must explicitly list the forbidden tools."""
        assert "pdf-inspector" in skill_md_body
        assert "perioperative_safety_skill" in skill_md_body
        assert "drug_interaction_skill" in skill_md_body

    def test_prompt_docs_do_not_use_specific_cns_drug_examples(self, skill_md_body):
        """Agent-facing prompt docs must not seed non-patient-specific CNS drug queries."""
        prompt_paths = [
            Path(_SKILL_MD_PATH),
            Path(_SKILL_MD_PATH).with_name("tools.md"),
            Path(_SKILL_MD_PATH).with_name("boundary.md"),
        ]
        combined = "\n".join(p.read_text(encoding="utf-8").lower() for p in prompt_paths)

        assert "candidate_drug_list" in combined
        assert "osimertinib" not in combined
        assert "奥希替尼" not in combined
