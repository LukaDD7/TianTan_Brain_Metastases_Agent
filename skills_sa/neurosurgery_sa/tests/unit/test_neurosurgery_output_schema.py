"""
tests/unit/test_neurosurgery_output_schema.py — Gate 7: Unit tests for NeurosurgeryOutput schema.

Tests Pydantic validation of NeurosurgeryOutput without any LLM calls.
All inputs are constructed directly as dicts and validated via model_validate().
"""

import sys
import os
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../../")))

from schemas.v6_expert_schemas import NeurosurgeryOutput


def _valid_cited_claim(**overrides) -> dict:
    """Return a minimal valid CitedClaim dict."""
    base = {
        "claim": "病灶最大径3.5cm伴中线移位，需紧急手术减压",
        "citation": "[Local: NCCN CNS, Page 12]",
        "source_core_summary": "NCCN CNS: midline shift >5mm → surgical decompression",
        "evidence_level": "Level 4",
        "claim_type": "surgical_indication",
        "citation_type": "local_guideline",
        "verification_method": "local_grep",
        "verification_evidence": "NCCN CNS Page 12: midline shift >5mm → surgical decompression recommended",
        "verified": True,
        "source_agent": "neurosurgery-specialist",
    }
    base.update(overrides)
    return base


def _valid_kdp_vote(kdp_id: str, chosen_option: str) -> dict:
    return {
        "kdp_id": kdp_id,
        "chosen_option": chosen_option,
        "confidence": 0.85,
        "evidence_level": "Level 2",
        "rationale_summary": f"Test rationale for {kdp_id}",
    }


def _valid_neurosurgery_output(**overrides) -> dict:
    """Return a complete valid NeurosurgeryOutput dict."""
    base = {
        "reasoning": "病灶3.5cm伴中线移位。NCCN grep确认手术指征。ASA II级，无出血风险。",
        "surgical_urgency": "emergency",
        "surgical_goal": "resection",
        "surgical_rationale": [_valid_cited_claim()],
        "anesthesia_risk_asa": 2,
        "bleeding_risk_concern": False,
        "medication_holding": ["阿司匹林: 术前停药7天"],
        "local_rejected_alternatives": ["SRS: 病灶>3cm不适合单次SRS"],
        "kdp_votes": [
            _valid_kdp_vote("surgery_indication", "yes_resection"),
            _valid_kdp_vote("treatment_urgency", "emergency"),
            _valid_kdp_vote("local_therapy_modality", "surgery"),
        ],
        "decision_confidence": 0.88,
    }
    base.update(overrides)
    return base


class TestNeurosurgeryOutputValid:

    def test_minimal_valid_output(self):
        """Full valid output passes Pydantic validation."""
        data = _valid_neurosurgery_output()
        obj = NeurosurgeryOutput.model_validate(data)
        assert obj.surgical_urgency == "emergency"
        assert obj.surgical_goal == "resection"
        assert obj.anesthesia_risk_asa == 2
        assert obj.bleeding_risk_concern is False

    def test_unknown_asa_is_null_not_a_guessed_score(self):
        obj = NeurosurgeryOutput.model_validate(
            _valid_neurosurgery_output(anesthesia_risk_asa=None))
        assert obj.anesthesia_risk_asa is None

    @pytest.mark.parametrize("score", [0, 5, 6])
    def test_asa_score_outside_one_to_four_is_rejected(self, score):
        with pytest.raises(Exception):
            NeurosurgeryOutput.model_validate(
                _valid_neurosurgery_output(anesthesia_risk_asa=score))

    def test_surgical_urgency_elective(self):
        obj = NeurosurgeryOutput.model_validate(
            _valid_neurosurgery_output(surgical_urgency="elective", surgical_goal="biopsy")
        )
        assert obj.surgical_urgency == "elective"
        assert obj.surgical_goal == "biopsy"

    def test_surgical_urgency_not_recommended(self):
        obj = NeurosurgeryOutput.model_validate(
            _valid_neurosurgery_output(
                surgical_urgency="not_recommended",
                surgical_goal="none",
                medication_holding=[],
            )
        )
        assert obj.surgical_urgency == "not_recommended"
        assert obj.surgical_goal == "none"

    def test_kdp_votes_all_three_present(self):
        obj = NeurosurgeryOutput.model_validate(_valid_neurosurgery_output())
        kdp_ids = {v.kdp_id for v in obj.kdp_votes}
        assert "surgery_indication" in kdp_ids
        assert "treatment_urgency" in kdp_ids
        assert "local_therapy_modality" in kdp_ids

    def test_kdp_votes_empty_list_is_valid(self):
        """kdp_votes has default_factory=list — empty list is valid."""
        obj = NeurosurgeryOutput.model_validate(_valid_neurosurgery_output(kdp_votes=[]))
        assert obj.kdp_votes == []

    def test_decision_confidence_within_bounds(self):
        obj = NeurosurgeryOutput.model_validate(
            _valid_neurosurgery_output(decision_confidence=0.5)
        )
        assert 0.0 <= obj.decision_confidence <= 1.0

    def test_medication_holding_list(self):
        obj = NeurosurgeryOutput.model_validate(
            _valid_neurosurgery_output(
                medication_holding=["阿司匹林: 术前停药7天", "厄洛替尼: 术前停药5天"]
            )
        )
        assert len(obj.medication_holding) == 2

    def test_local_rejected_alternatives_list(self):
        obj = NeurosurgeryOutput.model_validate(_valid_neurosurgery_output())
        assert isinstance(obj.local_rejected_alternatives, list)

    def test_surgical_rationale_citation_fields(self):
        """All CitedClaim self-verification fields survive round-trip."""
        obj = NeurosurgeryOutput.model_validate(_valid_neurosurgery_output())
        claim = obj.surgical_rationale[0]
        assert claim.claim_type == "surgical_indication"
        assert claim.citation_type == "local_guideline"
        assert claim.verification_method == "local_grep"
        assert claim.verified is True
        assert claim.source_agent == "neurosurgery-specialist"

    def test_model_dump_round_trip(self):
        """model_validate(model_dump()) produces identical object."""
        data = _valid_neurosurgery_output()
        obj1 = NeurosurgeryOutput.model_validate(data)
        obj2 = NeurosurgeryOutput.model_validate(obj1.model_dump())
        assert obj1.surgical_urgency == obj2.surgical_urgency
        assert obj1.surgical_goal == obj2.surgical_goal
        assert obj1.decision_confidence == obj2.decision_confidence


class TestNeurosurgeryOutputInvalid:

    def test_invalid_surgical_urgency_rejected(self):
        """surgical_urgency must be one of the Literal values."""
        with pytest.raises(Exception):
            NeurosurgeryOutput.model_validate(
                _valid_neurosurgery_output(surgical_urgency="maybe")
            )

    def test_invalid_surgical_goal_rejected(self):
        """surgical_goal must be one of the Literal values."""
        with pytest.raises(Exception):
            NeurosurgeryOutput.model_validate(
                _valid_neurosurgery_output(surgical_goal="ablation")
            )

    def test_decision_confidence_above_1_rejected(self):
        """decision_confidence > 1.0 must be rejected."""
        with pytest.raises(Exception):
            NeurosurgeryOutput.model_validate(
                _valid_neurosurgery_output(decision_confidence=1.5)
            )

    def test_decision_confidence_below_0_rejected(self):
        """decision_confidence < 0.0 must be rejected."""
        with pytest.raises(Exception):
            NeurosurgeryOutput.model_validate(
                _valid_neurosurgery_output(decision_confidence=-0.1)
            )

    def test_missing_reasoning_field_rejected(self):
        """reasoning is a required string field."""
        data = _valid_neurosurgery_output()
        del data["reasoning"]
        with pytest.raises(Exception):
            NeurosurgeryOutput.model_validate(data)

    def test_anesthesia_risk_asa_must_be_int(self):
        """anesthesia_risk_asa must be an integer."""
        with pytest.raises(Exception):
            NeurosurgeryOutput.model_validate(
                _valid_neurosurgery_output(anesthesia_risk_asa="high")
            )
