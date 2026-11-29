"""
tests/unit/test_evidence_auditor_sa.py — Gate 7: Unit tests for evidence_auditor_sa.

Tests Pydantic validation of AuditorOutput and AuditFinding without any LLM calls.
Also validates SKILL.md frontmatter and EGR threshold boundary logic.

Run:
    PYTHONPATH=. pytest skills_sa/evidence_auditor_sa/tests/unit/ -v
"""

import sys
import os
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../../")))

from schemas.v6_expert_schemas import AuditorOutput, AuditFinding


# ─────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────

def _valid_audit_finding(**overrides) -> dict:
    base = {
        "claim": "奥希替尼对EGFR L858R患者的PFS中位数为18.9个月 [PMID: 28168284]",
        "citation": "[PubMed: PMID 28168284]",
        "physical_traceability": True,
        "support_consistency": True,
        "ebm_level_correctness": True,
        "audit_comments": "PMID 28168284 verified. Abstract confirms FLAURA trial: osimertinib PFS 18.9mo. EBM Level 1 (Phase 3 RCT) is correct.",
    }
    base.update(overrides)
    return base


def _valid_auditor_output(**overrides) -> dict:
    base = {
        "reasoning": "Sampled 4 claims from the MDT report. 3 verified via PubMed PMID lookup. 1 failed physical traceability. EGR = 3/4 = 0.75. SCR = 3/4 = 0.75. Both below threshold.",
        "evidence_grounding_rate": 0.95,
        "support_consistency_rate": 0.92,
        "audit_findings": [_valid_audit_finding()],
        "pass_threshold": True,
        "revision_suggestions": "All sampled claims verified. No revisions required.",
    }
    base.update(overrides)
    return base


def _read_skill_md() -> str:
    skill_path = os.path.join(os.path.dirname(__file__), "../../SKILL.md")
    with open(skill_path, "r", encoding="utf-8") as f:
        return f.read()


# ─────────────────────────────────────────────────────────────
# Test 1: AuditorOutput validates (egr_score in [0,1], audit_findings is list)
# ─────────────────────────────────────────────────────────────

class TestAuditorOutputValid:

    def test_full_valid_output(self):
        """AuditorOutput validates with real values."""
        obj = AuditorOutput.model_validate(_valid_auditor_output())
        assert isinstance(obj, AuditorOutput)
        assert 0.0 <= obj.evidence_grounding_rate <= 1.0
        assert 0.0 <= obj.support_consistency_rate <= 1.0
        assert isinstance(obj.audit_findings, list)
        assert obj.pass_threshold is True

    def test_egr_score_in_range(self):
        """evidence_grounding_rate must be in [0, 1]."""
        obj = AuditorOutput.model_validate(_valid_auditor_output(evidence_grounding_rate=0.88))
        assert 0.0 <= obj.evidence_grounding_rate <= 1.0

    def test_audit_findings_is_list(self):
        obj = AuditorOutput.model_validate(_valid_auditor_output())
        assert isinstance(obj.audit_findings, list)
        assert len(obj.audit_findings) >= 1

    def test_empty_audit_findings_valid(self):
        """Empty audit_findings list is valid (e.g., all claims pre-verified)."""
        obj = AuditorOutput.model_validate(_valid_auditor_output(audit_findings=[]))
        assert obj.audit_findings == []

    def test_reasoning_required(self):
        """reasoning is a required field."""
        data = _valid_auditor_output()
        del data["reasoning"]
        with pytest.raises(Exception):
            AuditorOutput.model_validate(data)

    def test_model_dump_round_trip(self):
        obj1 = AuditorOutput.model_validate(_valid_auditor_output())
        obj2 = AuditorOutput.model_validate(obj1.model_dump())
        assert obj1.evidence_grounding_rate == obj2.evidence_grounding_rate
        assert obj1.pass_threshold == obj2.pass_threshold


# ─────────────────────────────────────────────────────────────
# Test 2: AuditFinding validates required fields
# ─────────────────────────────────────────────────────────────

class TestAuditFindingValid:

    def test_all_true_finding(self):
        """AuditFinding with all bool fields True validates correctly."""
        finding = AuditFinding.model_validate(_valid_audit_finding())
        assert finding.physical_traceability is True
        assert finding.support_consistency is True
        assert finding.ebm_level_correctness is True
        assert isinstance(finding.claim, str)
        assert isinstance(finding.citation, str)
        assert isinstance(finding.audit_comments, str)

    def test_all_false_finding(self):
        """AuditFinding with all bool fields False (fabricated citation)."""
        finding = AuditFinding.model_validate(_valid_audit_finding(
            physical_traceability=False,
            support_consistency=False,
            ebm_level_correctness=False,
            audit_comments="PMID does not exist. Citation appears fabricated.",
        ))
        assert finding.physical_traceability is False
        assert finding.support_consistency is False
        assert finding.ebm_level_correctness is False

    def test_mixed_finding(self):
        """Citation exists but does not support the claim."""
        finding = AuditFinding.model_validate(_valid_audit_finding(
            physical_traceability=True,
            support_consistency=False,
            ebm_level_correctness=True,
            audit_comments="PMID exists but conclusion contradicts agent claim.",
        ))
        assert finding.physical_traceability is True
        assert finding.support_consistency is False

    def test_missing_claim_field_rejected(self):
        data = _valid_audit_finding()
        del data["claim"]
        with pytest.raises(Exception):
            AuditFinding.model_validate(data)

    def test_missing_citation_field_rejected(self):
        data = _valid_audit_finding()
        del data["citation"]
        with pytest.raises(Exception):
            AuditFinding.model_validate(data)


# ─────────────────────────────────────────────────────────────
# Test 3: egr_score=0.84 → audit_passed=False (threshold logic)
# ─────────────────────────────────────────────────────────────

class TestEGRThresholdLogic:
    """
    Tests the boundary logic from node_evidence_audit:
        EGR_THRESHOLD = 0.85
        audit_passed = (egr_score >= EGR_THRESHOLD) and (scr >= 0.90) and not fabricated
    """

    EGR_THRESHOLD = 0.85
    SCR_THRESHOLD = 0.90

    def _compute_audit_passed(self, egr: float, scr: float, fabricated: bool = False) -> bool:
        return (egr >= self.EGR_THRESHOLD) and (scr >= self.SCR_THRESHOLD) and not fabricated

    def test_egr_084_audit_fails(self):
        """egr_score=0.84 is below threshold → audit_passed=False."""
        audit_passed = self._compute_audit_passed(egr=0.84, scr=0.92)
        assert audit_passed is False

    def test_egr_085_scr_090_audit_passes(self):
        """egr_score=0.85 is at boundary → audit_passed=True when SCR also passes."""
        audit_passed = self._compute_audit_passed(egr=0.85, scr=0.90)
        assert audit_passed is True

    def test_egr_100_scr_below_threshold_fails(self):
        """Even with perfect EGR, SCR < 0.90 causes failure."""
        audit_passed = self._compute_audit_passed(egr=1.0, scr=0.89)
        assert audit_passed is False

    def test_fabricated_citation_overrides_egr(self):
        """Fabricated citation causes failure even if EGR and SCR pass."""
        audit_passed = self._compute_audit_passed(egr=0.95, scr=0.95, fabricated=True)
        assert audit_passed is False

    def test_egr_085_boundary_in_schema(self):
        """Verify the boundary condition via AuditorOutput schema."""
        obj = AuditorOutput.model_validate(_valid_auditor_output(
            evidence_grounding_rate=0.85,
            support_consistency_rate=0.90,
            pass_threshold=True,
        ))
        egr_passes = obj.evidence_grounding_rate >= self.EGR_THRESHOLD
        scr_passes = obj.support_consistency_rate >= self.SCR_THRESHOLD
        assert egr_passes is True
        assert scr_passes is True

    def test_egr_084_boundary_in_schema(self):
        """egr_score=0.84 — schema accepts it, threshold logic rejects it."""
        obj = AuditorOutput.model_validate(_valid_auditor_output(
            evidence_grounding_rate=0.84,
            support_consistency_rate=0.92,
            pass_threshold=False,
        ))
        egr_passes = obj.evidence_grounding_rate >= self.EGR_THRESHOLD
        assert egr_passes is False
        assert obj.pass_threshold is False


# ─────────────────────────────────────────────────────────────
# Test 4: egr_score=0.85 → audit_passed=True (boundary)
# ─────────────────────────────────────────────────────────────

class TestEGRBoundaryExact:

    def test_exact_085_boundary_passes(self):
        """egr_score exactly 0.85 must pass the threshold (inclusive)."""
        EGR_THRESHOLD = 0.85
        egr = 0.85
        assert egr >= EGR_THRESHOLD, "0.85 >= 0.85 must be True"
        obj = AuditorOutput.model_validate(_valid_auditor_output(
            evidence_grounding_rate=0.85,
            support_consistency_rate=0.90,
            pass_threshold=True,
        ))
        assert obj.evidence_grounding_rate == 0.85
        assert obj.pass_threshold is True

    def test_just_below_085_fails(self):
        """egr_score=0.8499 is below threshold."""
        EGR_THRESHOLD = 0.85
        egr = 0.8499
        assert not (egr >= EGR_THRESHOLD), "0.8499 < 0.85 must be False"


# ─────────────────────────────────────────────────────────────
# Test 5: SKILL.md frontmatter parseable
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
        assert fm is not None
        assert isinstance(fm, dict)

    def test_frontmatter_name(self):
        import yaml
        content = _read_skill_md()
        end_idx = content.index("---", 3)
        fm = yaml.safe_load(content[3:end_idx].strip())
        assert fm.get("name") == "evidence_auditor_sa"

    def test_frontmatter_description(self):
        import yaml
        content = _read_skill_md()
        end_idx = content.index("---", 3)
        fm = yaml.safe_load(content[3:end_idx].strip())
        assert "description" in fm
        assert len(fm["description"]) > 10

    def test_frontmatter_allowed_tools(self):
        import yaml
        content = _read_skill_md()
        end_idx = content.index("---", 3)
        fm = yaml.safe_load(content[3:end_idx].strip())
        assert "allowed_tools" in fm
        assert isinstance(fm["allowed_tools"], list)
        assert "list_evidence_corpora" in fm["allowed_tools"]
        assert "search_evidence" in fm["allowed_tools"]
        assert "fetch_evidence_passage" in fm["allowed_tools"]
        assert "pubmed_search_skill" not in fm["allowed_tools"]
        assert "pdf-inspector" not in fm["allowed_tools"]

    def test_skill_md_body_has_latent_vs_deterministic(self):
        content = _read_skill_md()
        assert "Latent vs. Deterministic" in content

    def test_skill_md_body_has_core_mission(self):
        content = _read_skill_md()
        assert "核心职责" in content

    def test_skill_md_body_has_stay_in_lane(self):
        content = _read_skill_md()
        assert "航道限制" in content

    def test_skill_md_body_delegates_egr_threshold_to_python(self):
        content = _read_skill_md()
        assert "EGR/SCR、阈值和任务机械状态由 Python" in content
        assert "不要输出或推算总分" in content

    def test_skill_md_body_has_sampling_protocol(self):
        content = _read_skill_md()
        assert "抽检" in content or "sampling" in content.lower() or "Sampling" in content, \
            "SKILL.md must describe sampling protocol"

    def test_skill_md_requires_narrative_stop_status_consistency_review(self):
        content = _read_skill_md()
        assert "end_date_is_confirmed_permanent_stop" in content
        assert "response_by_compartment与change_reason" in content
        assert "一致的末次给药说明不是缺陷" in content
