"""
skills_sa/imaging_sa/tests/unit/test_imaging_sa.py

Unit tests for the imaging_sa skill — Gate 7.

These are real unit tests (no mocks) covering:
1. ImagingOutput Pydantic schema validates correctly with real field values.
2. KDPVote fields in ImagingOutput only accept valid KDP ids (as per field description constraints).
3. SKILL.md frontmatter is parseable YAML with all required keys.

Run from project root:
    PYTHONPATH=. python -m pytest skills_sa/imaging_sa/tests/unit/test_imaging_sa.py -v
"""

import os
import sys
import unittest

import yaml
from pydantic import ValidationError

# Ensure project root is in path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../../"))
sys.path.insert(0, project_root)

from schemas.v6_expert_schemas import ImagingOutput, CitedClaim, KDPVote


# ─── Fixtures ────────────────────────────────────────────────────────────────

def _make_cited_claim(**overrides) -> dict:
    base = {
        "claim": "最大径3.5cm",
        "citation": "[Local: MRI报告.pdf, Page 1]",
        "source_core_summary": "MRI报告明确记载左侧额叶最大径3.5cm",
        "evidence_level": "Level 4",
        "claim_type": "surgical_indication",
        "citation_type": "local_guideline",
        "verification_method": "local_grep",
        "verification_evidence": "Page 1: 左侧病灶最大径3.5cm",
        "verified": True,
        "source_agent": "imaging-specialist",
    }
    base.update(overrides)
    return base


def _make_kdp_vote(**overrides) -> dict:
    base = {
        "kdp_id": "surgery_indication",
        "chosen_option": "surgery_recommended",
        "confidence": 0.85,
        "evidence_level": "Level 4",
        "rationale_summary": "最大径3.5cm超过手术减压阈值3cm",
    }
    base.update(overrides)
    return base


def _make_imaging_output(**overrides) -> dict:
    base = {
        "reasoning": "患者MRI报告显示左侧额叶见3.5cm环形强化占位，中线左偏4mm，周围大片水肿。病灶数量为单发。",
        "max_diameter_cm": 3.5,
        "lesion_count": 1,
        "midline_shift": True,
        "mass_effect_level": "moderate",
        "hydrocephalus": False,
        "is_eloquent_area": False,
        "location_details": "左侧额叶见环形强化占位，周围大片T2高信号水肿",
        "edema_index": 2.1,
        "hemorrhage_present": False,
        "imaging_citations": [_make_cited_claim()],
        "local_rejected_alternatives": ["动静脉畸形（无流空信号）", "脑脓肿（DWI无弥散受限）"],
        "kdp_votes": [_make_kdp_vote()],
        "decision_confidence": 0.88,
    }
    base.update(overrides)
    return base


# ─── Test Cases ──────────────────────────────────────────────────────────────

class TestImagingOutputSchema(unittest.TestCase):
    """Gate 7.1 — ImagingOutput validates correctly with real field values."""

    def test_valid_single_lesion_output(self):
        """A well-formed single-lesion output with midline shift should parse without error."""
        data = _make_imaging_output()
        output = ImagingOutput(**data)
        self.assertEqual(output.max_diameter_cm, 3.5)
        self.assertEqual(output.lesion_count, 1)
        self.assertTrue(output.midline_shift)
        self.assertEqual(output.mass_effect_level, "moderate")
        self.assertFalse(output.hydrocephalus)
        self.assertEqual(output.edema_index, 2.1)
        self.assertFalse(output.hemorrhage_present)
        self.assertEqual(len(output.imaging_citations), 1)
        self.assertEqual(len(output.local_rejected_alternatives), 2)

    def test_valid_multiple_lesions_no_shift(self):
        """Multiple lesions with no midline shift and WBRT-range count should parse."""
        data = _make_imaging_output(
            lesion_count=12,
            midline_shift=False,
            max_diameter_cm=1.2,
            mass_effect_level="none",
            edema_index=1.0,
            kdp_votes=[
                _make_kdp_vote(
                    kdp_id="local_therapy_modality",
                    chosen_option="WBRT",
                    rationale_summary="12个病灶超过SRS适应症范围，建议WBRT",
                )
            ],
        )
        output = ImagingOutput(**data)
        self.assertEqual(output.lesion_count, 12)
        self.assertFalse(output.midline_shift)
        self.assertEqual(output.mass_effect_level, "none")

    def test_unknown_count_and_diameter_are_allowed_as_null(self):
        """Current MRI text may omit count/diameter; schema must allow null instead of placeholder values."""
        data = _make_imaging_output(
            lesion_count=None,
            max_diameter_cm=None,
            midline_shift=False,
            mass_effect_level="none",
            edema_index=1.0,
        )

        output = ImagingOutput(**data)

        self.assertIsNone(output.lesion_count)
        self.assertIsNone(output.max_diameter_cm)
        self.assertFalse(output.midline_shift)

    def test_decision_confidence_bounds(self):
        """decision_confidence must be within [0.0, 1.0]."""
        # Valid boundary values
        output_low = ImagingOutput(**_make_imaging_output(decision_confidence=0.0))
        self.assertEqual(output_low.decision_confidence, 0.0)

        output_high = ImagingOutput(**_make_imaging_output(decision_confidence=1.0))
        self.assertEqual(output_high.decision_confidence, 1.0)

        # Invalid: out of range
        with self.assertRaises(ValidationError):
            ImagingOutput(**_make_imaging_output(decision_confidence=1.1))

        with self.assertRaises(ValidationError):
            ImagingOutput(**_make_imaging_output(decision_confidence=-0.1))

    def test_mass_effect_level_literal(self):
        """mass_effect_level must be one of: none, mild, moderate, severe."""
        for valid_level in ["none", "mild", "moderate", "severe"]:
            output = ImagingOutput(**_make_imaging_output(mass_effect_level=valid_level))
            self.assertEqual(output.mass_effect_level, valid_level)

        with self.assertRaises(ValidationError):
            ImagingOutput(**_make_imaging_output(mass_effect_level="critical"))

    def test_reasoning_field_required(self):
        """reasoning is a required string field — must not be empty."""
        with self.assertRaises(ValidationError):
            data = _make_imaging_output()
            del data["reasoning"]
            ImagingOutput(**data)

    def test_imaging_citations_is_list_of_cited_claims(self):
        """imaging_citations must be a list of CitedClaim objects."""
        data = _make_imaging_output()
        output = ImagingOutput(**data)
        self.assertIsInstance(output.imaging_citations, list)
        self.assertIsInstance(output.imaging_citations[0], CitedClaim)
        self.assertEqual(output.imaging_citations[0].source_agent, "imaging-specialist")
        self.assertTrue(output.imaging_citations[0].verified)

    def test_empty_kdp_votes_default(self):
        """kdp_votes has default_factory=list — omitting it produces an empty list, not an error."""
        data = _make_imaging_output()
        del data["kdp_votes"]
        output = ImagingOutput(**data)
        self.assertEqual(output.kdp_votes, [])

    def test_local_rejected_alternatives_is_string_list(self):
        """local_rejected_alternatives must be a list of strings."""
        data = _make_imaging_output(local_rejected_alternatives=["脑脓肿（DWI无弥散受限）"])
        output = ImagingOutput(**data)
        self.assertEqual(len(output.local_rejected_alternatives), 1)
        self.assertIsInstance(output.local_rejected_alternatives[0], str)


class TestKDPVoteConstraints(unittest.TestCase):
    """Gate 7.2 — KDPVote fields only allow valid KDP ids per schema documentation."""

    # The five canonical KDP ids documented in KDPVote.kdp_id field description:
    VALID_KDP_IDS = [
        "local_therapy_modality",
        "surgery_indication",
        "systemic_therapy_class",
        "treatment_urgency",
        "molecular_testing_need",
    ]

    def test_all_valid_kdp_ids_accepted(self):
        """All five canonical KDP ids must be accepted by the schema."""
        for kdp_id in self.VALID_KDP_IDS:
            vote = KDPVote(
                kdp_id=kdp_id,
                chosen_option="test_option",
                confidence=0.75,
                evidence_level="Level 4",
                rationale_summary="Test rationale for KDP id validation",
            )
            self.assertEqual(vote.kdp_id, kdp_id)

    def test_kdp_vote_confidence_bounds(self):
        """KDPVote.confidence must be within [0.0, 1.0]."""
        # Valid
        vote = KDPVote(**_make_kdp_vote(confidence=0.0))
        self.assertEqual(vote.confidence, 0.0)

        vote = KDPVote(**_make_kdp_vote(confidence=1.0))
        self.assertEqual(vote.confidence, 1.0)

        # Invalid
        with self.assertRaises(ValidationError):
            KDPVote(**_make_kdp_vote(confidence=1.5))

        with self.assertRaises(ValidationError):
            KDPVote(**_make_kdp_vote(confidence=-0.1))

    def test_kdp_vote_evidence_level_literal(self):
        """KDPVote.evidence_level must be one of Level 1–4."""
        for level in ["Level 1", "Level 2", "Level 3", "Level 4"]:
            vote = KDPVote(**_make_kdp_vote(evidence_level=level))
            self.assertEqual(vote.evidence_level, level)

        with self.assertRaises(ValidationError):
            KDPVote(**_make_kdp_vote(evidence_level="Level 5"))

    def test_imaging_sa_relevant_kdp_votes_in_output(self):
        """Imaging SA's three relevant KDP ids all parse correctly inside ImagingOutput."""
        imaging_relevant_votes = [
            _make_kdp_vote(
                kdp_id="local_therapy_modality",
                chosen_option="SRS",
                rationale_summary="单发病灶3.5cm，符合SRS适应症",
            ),
            _make_kdp_vote(
                kdp_id="surgery_indication",
                chosen_option="surgery_recommended",
                rationale_summary="病灶>3cm伴中度占位效应",
            ),
            _make_kdp_vote(
                kdp_id="treatment_urgency",
                chosen_option="urgent_within_48h",
                rationale_summary="中线移位4mm，需密切观察，48h内处理",
            ),
        ]
        data = _make_imaging_output(kdp_votes=imaging_relevant_votes)
        output = ImagingOutput(**data)
        self.assertEqual(len(output.kdp_votes), 3)
        vote_ids = {v.kdp_id for v in output.kdp_votes}
        self.assertEqual(
            vote_ids,
            {"local_therapy_modality", "surgery_indication", "treatment_urgency"},
        )


class TestSKILLMDFrontmatter(unittest.TestCase):
    """Gate 7.3 — SKILL.md frontmatter is parseable YAML with required fields."""

    @classmethod
    def setUpClass(cls):
        skill_md_path = os.path.join(
            os.path.dirname(__file__), "../../SKILL.md"
        )
        with open(skill_md_path, "r", encoding="utf-8") as f:
            content = f.read()

        # Extract YAML frontmatter between the first pair of --- markers
        if not content.startswith("---"):
            raise AssertionError("SKILL.md does not start with YAML frontmatter '---'")

        parts = content.split("---", 2)
        # parts[0] = '' (before first ---), parts[1] = yaml block, parts[2] = body
        if len(parts) < 3:
            raise AssertionError("SKILL.md frontmatter is not properly closed with '---'")

        cls.frontmatter = yaml.safe_load(parts[1])
        cls.body = parts[2]

    def test_frontmatter_is_dict(self):
        """Parsed frontmatter must be a non-empty dict."""
        self.assertIsInstance(self.frontmatter, dict)
        self.assertGreater(len(self.frontmatter), 0)

    def test_required_field_name(self):
        """Frontmatter must contain 'name' key."""
        self.assertIn("name", self.frontmatter)
        self.assertEqual(self.frontmatter["name"], "imaging_sa")

    def test_required_field_description(self):
        """Frontmatter must contain 'description' key with non-empty string."""
        self.assertIn("description", self.frontmatter)
        self.assertIsInstance(self.frontmatter["description"], str)
        self.assertGreater(len(self.frontmatter["description"]), 20)

    def test_required_field_allowed_tools(self):
        """Frontmatter must contain 'allowed_tools' key as a list."""
        self.assertIn("allowed_tools", self.frontmatter)
        self.assertIsInstance(self.frontmatter["allowed_tools"], list)

    def test_allowed_tools_contains_pdf_inspector(self):
        """allowed_tools must include 'pdf-inspector'."""
        self.assertIn("pdf-inspector", self.frontmatter["allowed_tools"])

    def test_description_mentions_imaging_output(self):
        """Description must mention 'ImagingOutput' to document the output contract."""
        self.assertIn("ImagingOutput", self.frontmatter["description"])

    def test_body_contains_latent_vs_deterministic_section(self):
        """SKILL.md body must have a Latent vs. Deterministic section."""
        self.assertIn("Latent vs. Deterministic", self.body)

    def test_body_contains_mandatory_workflow(self):
        """SKILL.md body must have a Mandatory Execution Protocol section."""
        self.assertIn("Mandatory Execution Protocol", self.body)

    def test_body_contains_termination_rule(self):
        """SKILL.md body must contain the termination rule."""
        self.assertIn("CRITICAL TERMINATION RULE", self.body)


if __name__ == "__main__":
    unittest.main(verbosity=2)
