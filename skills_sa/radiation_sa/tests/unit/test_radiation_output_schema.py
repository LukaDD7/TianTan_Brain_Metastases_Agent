"""
tests/unit/test_radiation_output_schema.py — Gate 7: Unit tests for RadiationOutput schema.

Tests Pydantic validation of RadiationOutput, RecommendedRegimen, and HistoricalTreatment
without any LLM calls. All inputs are constructed directly as dicts.
"""

import sys
import os
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../../")))

from schemas.v6_expert_schemas import RadiationOutput, RecommendedRegimen, HistoricalTreatment


def _valid_cited_claim(**overrides) -> dict:
    base = {
        "claim": "SRS单次24Gy适用于≤2cm脑转移灶",
        "citation": "[Local: NCCN CNS 2026 v2, Dose Table]",
        "source_core_summary": "NCCN CNS: SRS 24Gy/1f for lesions ≤2cm",
        "evidence_level": "Level 1",
        "claim_type": "dose_regimen",
        "citation_type": "local_guideline",
        "verification_method": "safety_invariant",
        "verification_evidence": "SI-002: SRS ≤24Gy 安全上限校验通过",
        "verified": True,
        "source_agent": "radiation-oncology-specialist",
    }
    base.update(overrides)
    return base


def _valid_kdp_vote(kdp_id: str, chosen_option: str) -> dict:
    return {
        "kdp_id": kdp_id,
        "chosen_option": chosen_option,
        "confidence": 0.9,
        "evidence_level": "Level 1",
        "rationale_summary": f"Test rationale for {kdp_id}",
    }


def _valid_recommended_regimen(**overrides) -> dict:
    base = {
        "modality": "SRS",
        "dose_per_fraction_gy": 24.0,
        "fractions": 1,
        "total_dose_gy": 24.0,
        "intent": "current",
        "lesion_target": "右额叶转移灶 (2.0cm)",
        "rationale": "NCCN: SRS 24Gy/1f for ≤2cm lesion, radioresistant histology",
    }
    base.update(overrides)
    return base


def _valid_radiation_output(**overrides) -> dict:
    base = {
        "reasoning": (
            "黑色素瘤脑转移，放射抗性。1个病灶，最大径2.0cm。"
            "NCCN grep: SRS 24Gy/1f。pdf-inspector VLM确认剂量。双轨验证通过。"
        ),
        "is_radioresistant_histology": True,
        "radiation_modality": "SRS",
        "dose_fractionation": "24Gy/1f",
        "dose_dual_track_verified": True,
        "radionecrosis_risk_score": 0.12,
        "radiation_citations": [_valid_cited_claim()],
        "local_rejected_alternatives": ["WBRT: 单发病灶不需要全脑放疗"],
        "recommended_regimens": [_valid_recommended_regimen()],
        "historical_treatments": [],
        "kdp_votes": [
            _valid_kdp_vote("local_therapy_modality", "SRS"),
            _valid_kdp_vote("treatment_urgency", "elective"),
        ],
        "decision_confidence": 0.92,
    }
    base.update(overrides)
    return base


class TestRadiationOutputValid:

    def test_minimal_valid_srs_output(self):
        obj = RadiationOutput.model_validate(_valid_radiation_output())
        assert obj.radiation_modality == "SRS"
        assert obj.dose_fractionation == "24Gy/1f"
        assert obj.dose_dual_track_verified is True
        assert obj.is_radioresistant_histology is True

    def test_radionecrosis_score_null_allowed_as_not_computed(self):
        obj = RadiationOutput.model_validate(
            _valid_radiation_output(radionecrosis_risk_score=None)
        )
        assert obj.radionecrosis_risk_score is None

    def test_radionecrosis_score_omitted_defaults_to_null(self):
        payload = _valid_radiation_output()
        payload.pop("radionecrosis_risk_score")
        obj = RadiationOutput.model_validate(payload)
        assert obj.radionecrosis_risk_score is None

    def test_radionecrosis_score_cited_numeric_still_valid(self):
        obj = RadiationOutput.model_validate(_valid_radiation_output())
        assert obj.radionecrosis_risk_score == 0.12

    def test_radionecrosis_score_out_of_bounds_rejected(self):
        with pytest.raises(Exception):
            RadiationOutput.model_validate(
                _valid_radiation_output(radionecrosis_risk_score=1.4)
            )
        with pytest.raises(Exception):
            RadiationOutput.model_validate(
                _valid_radiation_output(radionecrosis_risk_score=-0.2)
            )

    def test_wbrt_modality(self):
        obj = RadiationOutput.model_validate(
            _valid_radiation_output(
                radiation_modality="WBRT",
                dose_fractionation="30Gy/10f",
                is_radioresistant_histology=False,
                recommended_regimens=[
                    _valid_recommended_regimen(
                        modality="WBRT",
                        dose_per_fraction_gy=3.0,
                        fractions=10,
                        total_dose_gy=30.0,
                    )
                ],
            )
        )
        assert obj.radiation_modality == "WBRT"

    def test_fsrt_modality(self):
        obj = RadiationOutput.model_validate(
            _valid_radiation_output(
                radiation_modality="fSRT",
                dose_fractionation="24Gy/3f",
                recommended_regimens=[
                    _valid_recommended_regimen(
                        modality="fSRT",
                        dose_per_fraction_gy=8.0,
                        fractions=3,
                        total_dose_gy=24.0,
                    )
                ],
            )
        )
        assert obj.radiation_modality == "fSRT"

    def test_hippocampal_sparing_wbrt(self):
        obj = RadiationOutput.model_validate(
            _valid_radiation_output(
                radiation_modality="Hippocampal-sparing WBRT",
                dose_fractionation="30Gy/10f (HA-WBRT)",
                recommended_regimens=[
                    _valid_recommended_regimen(
                        modality="Hippocampal-sparing WBRT",
                        dose_per_fraction_gy=3.0,
                        fractions=10,
                        total_dose_gy=30.0,
                    )
                ],
            )
        )
        assert obj.radiation_modality == "Hippocampal-sparing WBRT"

    def test_none_modality_empty_regimens(self):
        """none modality with empty recommended_regimens is valid."""
        obj = RadiationOutput.model_validate(
            _valid_radiation_output(
                radiation_modality="none",
                dose_fractionation="N/A",
                dose_dual_track_verified=False,
                recommended_regimens=[],
            )
        )
        assert obj.radiation_modality == "none"
        assert obj.recommended_regimens == []

    def test_kdp_votes_present(self):
        obj = RadiationOutput.model_validate(_valid_radiation_output())
        kdp_ids = {v.kdp_id for v in obj.kdp_votes}
        assert "local_therapy_modality" in kdp_ids
        assert "treatment_urgency" in kdp_ids

    def test_decision_confidence_within_bounds(self):
        obj = RadiationOutput.model_validate(
            _valid_radiation_output(decision_confidence=0.75)
        )
        assert 0.0 <= obj.decision_confidence <= 1.0

    def test_recommended_regimen_intent_current(self):
        obj = RadiationOutput.model_validate(_valid_radiation_output())
        assert obj.recommended_regimens[0].intent == "current"

    def test_recommended_regimen_alternative_considered(self):
        obj = RadiationOutput.model_validate(
            _valid_radiation_output(
                recommended_regimens=[
                    _valid_recommended_regimen(intent="current"),
                    _valid_recommended_regimen(
                        modality="fSRT",
                        dose_per_fraction_gy=8.0,
                        fractions=3,
                        total_dose_gy=24.0,
                        intent="alternative_considered",
                        rationale="Alternative considered for eloquent cortex proximity",
                    ),
                ]
            )
        )
        intents = [r.intent for r in obj.recommended_regimens]
        assert "current" in intents
        assert "alternative_considered" in intents

    def test_historical_treatments_do_not_trigger_guardrail(self):
        """Historical treatments with high doses are valid (no guardrail on this field)."""
        obj = RadiationOutput.model_validate(
            _valid_radiation_output(
                historical_treatments=[
                    {
                        "modality": "GammaKnife",
                        "center_dose_gy": 22.0,
                        "peripheral_dose_gy": 14.0,
                        "year": 2023,
                        "response": "PR 6个月后进展",
                    }
                ]
            )
        )
        assert len(obj.historical_treatments) == 1
        assert obj.historical_treatments[0].modality == "GammaKnife"

    def test_radiation_citations_self_verification_fields(self):
        obj = RadiationOutput.model_validate(_valid_radiation_output())
        claim = obj.radiation_citations[0]
        assert claim.claim_type == "dose_regimen"
        assert claim.citation_type == "local_guideline"
        assert claim.verified is True
        assert claim.source_agent == "radiation-oncology-specialist"

    def test_model_dump_round_trip(self):
        data = _valid_radiation_output()
        obj1 = RadiationOutput.model_validate(data)
        obj2 = RadiationOutput.model_validate(obj1.model_dump())
        assert obj1.radiation_modality == obj2.radiation_modality
        assert obj1.dose_fractionation == obj2.dose_fractionation
        assert obj1.dose_dual_track_verified == obj2.dose_dual_track_verified


class TestRadiationOutputInvalid:

    def test_invalid_radiation_modality_rejected(self):
        with pytest.raises(Exception):
            RadiationOutput.model_validate(
                _valid_radiation_output(radiation_modality="Proton")
            )

    def test_decision_confidence_above_1_rejected(self):
        with pytest.raises(Exception):
            RadiationOutput.model_validate(
                _valid_radiation_output(decision_confidence=1.1)
            )

    def test_decision_confidence_below_0_rejected(self):
        with pytest.raises(Exception):
            RadiationOutput.model_validate(
                _valid_radiation_output(decision_confidence=-0.01)
            )

    def test_missing_reasoning_field_rejected(self):
        data = _valid_radiation_output()
        del data["reasoning"]
        with pytest.raises(Exception):
            RadiationOutput.model_validate(data)

    def test_recommended_regimen_dose_above_80gy_rejected(self):
        """total_dose_gy has le=80.0 constraint."""
        with pytest.raises(Exception):
            RadiationOutput.model_validate(
                _valid_radiation_output(
                    recommended_regimens=[
                        _valid_recommended_regimen(total_dose_gy=90.0)
                    ]
                )
            )

    def test_recommended_regimen_invalid_intent_rejected(self):
        with pytest.raises(Exception):
            RadiationOutput.model_validate(
                _valid_radiation_output(
                    recommended_regimens=[
                        _valid_recommended_regimen(intent="maybe")
                    ]
                )
            )

    def test_recommended_regimen_invalid_modality_rejected(self):
        with pytest.raises(Exception):
            RadiationOutput.model_validate(
                _valid_radiation_output(
                    recommended_regimens=[
                        _valid_recommended_regimen(modality="Proton")
                    ]
                )
            )


class TestRecommendedRegimenStandalone:

    def test_srs_regimen_valid(self):
        reg = RecommendedRegimen.model_validate(_valid_recommended_regimen())
        assert reg.modality == "SRS"
        assert reg.total_dose_gy == 24.0

    def test_optional_fields_none(self):
        reg = RecommendedRegimen.model_validate(
            {"modality": "WBRT", "intent": "current"}
        )
        assert reg.dose_per_fraction_gy is None
        assert reg.fractions is None
        assert reg.total_dose_gy is None


class TestHistoricalTreatmentStandalone:

    def test_gamma_knife_valid(self):
        ht = HistoricalTreatment.model_validate(
            {
                "modality": "GammaKnife",
                "center_dose_gy": 22.0,
                "peripheral_dose_gy": 14.0,
                "year": 2022,
                "response": "CR",
            }
        )
        assert ht.modality == "GammaKnife"
        assert ht.center_dose_gy == 22.0

    def test_chemotherapy_entry_valid(self):
        ht = HistoricalTreatment.model_validate(
            {"modality": "chemotherapy", "year": 2021, "response": "PD"}
        )
        assert ht.modality == "chemotherapy"
        assert ht.dose_per_fraction_gy is None
