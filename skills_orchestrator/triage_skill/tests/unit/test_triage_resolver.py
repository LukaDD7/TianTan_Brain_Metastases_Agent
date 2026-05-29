"""
tests/unit/test_triage_resolver.py — Gate 7: Unit tests for deterministic triage routing.

Tests triage_resolver.resolve_triage_agents() with pure Python, no LLM calls.
"""

import sys
import os
import pytest

# Ensure project root is in path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../..")))

from skills_orchestrator.triage_skill.scripts.triage_resolver import resolve_triage_agents


class TestResolveTriageAgents:
    """Deterministic unit tests for the routing logic."""

    def test_all_flags_true(self):
        """All flags on → all 5 specialists summoned."""
        flags = {
            "has_cns_metastases": True,
            "primary_tumor_known": True,
            "has_mass_effect_or_hydrocephalus": True,
            "needs_molecular_testing": True,
            "has_known_actionable_biomarker": True,
        }
        agents = resolve_triage_agents(flags)
        assert "imaging-specialist" in agents
        assert "radiation-oncology-specialist" in agents
        assert "neurosurgery-specialist" in agents
        assert "primary-oncology-specialist" in agents
        assert "molecular-pathology-specialist" in agents
        assert len(agents) == 5

    def test_minimal_flags(self):
        """All flags false → only imaging-specialist (baseline)."""
        flags = {
            "has_cns_metastases": False,
            "primary_tumor_known": False,
            "has_mass_effect_or_hydrocephalus": False,
            "needs_molecular_testing": False,
            "has_known_actionable_biomarker": False,
        }
        agents = resolve_triage_agents(flags)
        assert agents == ["imaging-specialist"]

    def test_cns_only(self):
        """CNS mets → imaging + radiation-oncology."""
        flags = {
            "has_cns_metastases": True,
            "primary_tumor_known": False,
            "has_mass_effect_or_hydrocephalus": False,
            "needs_molecular_testing": False,
            "has_known_actionable_biomarker": False,
        }
        agents = resolve_triage_agents(flags)
        assert "imaging-specialist" in agents
        assert "radiation-oncology-specialist" in agents
        assert "neurosurgery-specialist" not in agents
        assert len(agents) == 2

    def test_mass_effect_triggers_neurosurgery(self):
        """Mass effect → neurosurgery-specialist must be included."""
        flags = {
            "has_cns_metastases": False,
            "primary_tumor_known": False,
            "has_mass_effect_or_hydrocephalus": True,
            "needs_molecular_testing": False,
            "has_known_actionable_biomarker": False,
        }
        agents = resolve_triage_agents(flags)
        assert "neurosurgery-specialist" in agents

    def test_primary_known_triggers_oncology(self):
        """Known primary → primary-oncology-specialist."""
        flags = {
            "has_cns_metastases": False,
            "primary_tumor_known": True,
            "has_mass_effect_or_hydrocephalus": False,
            "needs_molecular_testing": False,
            "has_known_actionable_biomarker": False,
        }
        agents = resolve_triage_agents(flags)
        assert "primary-oncology-specialist" in agents

    def test_molecular_testing_triggers_pathology(self):
        """Molecular testing needed → molecular-pathology-specialist."""
        flags = {
            "has_cns_metastases": False,
            "primary_tumor_known": False,
            "has_mass_effect_or_hydrocephalus": False,
            "needs_molecular_testing": True,
            "has_known_actionable_biomarker": False,
        }
        agents = resolve_triage_agents(flags)
        assert "molecular-pathology-specialist" in agents

    def test_known_actionable_biomarker_triggers_pathology(self):
        """Known actionable biomarker still needs molecular interpretation."""
        flags = {
            "has_cns_metastases": True,
            "primary_tumor_known": True,
            "has_mass_effect_or_hydrocephalus": False,
            "needs_molecular_testing": False,
            "has_known_actionable_biomarker": True,
        }
        agents = resolve_triage_agents(flags)
        assert "molecular-pathology-specialist" in agents

    def test_output_is_sorted(self):
        """Output must be deterministically sorted."""
        flags = {
            "has_cns_metastases": True,
            "primary_tumor_known": True,
            "has_mass_effect_or_hydrocephalus": True,
            "needs_molecular_testing": True,
            "has_known_actionable_biomarker": True,
        }
        agents = resolve_triage_agents(flags)
        assert agents == sorted(agents)

    def test_empty_flags_dict(self):
        """Empty dict → only imaging-specialist (baseline)."""
        agents = resolve_triage_agents({})
        assert agents == ["imaging-specialist"]

    def test_extra_unknown_flags_ignored(self):
        """Unknown flags are safely ignored via .get()."""
        flags = {
            "has_cns_metastases": True,
            "unknown_future_flag": True,
        }
        agents = resolve_triage_agents(flags)
        assert "imaging-specialist" in agents
        assert "radiation-oncology-specialist" in agents

    def test_suspected_cns_also_triggers_radiation(self):
        """Resolver also checks 'suspected_cns_metastases' for backward compat."""
        flags = {
            "has_cns_metastases": False,
            "suspected_cns_metastases": True,
        }
        agents = resolve_triage_agents(flags)
        assert "radiation-oncology-specialist" in agents
