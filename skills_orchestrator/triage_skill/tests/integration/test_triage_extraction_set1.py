"""Optional live-LLM triage extraction checks for real Set-1 private cases.

These tests verify the LLM can correctly extract TriageIndicators from real
patient text, and that those indicators feed into the deterministic resolver
to produce the correct SA routing.

Run explicitly:
    RUN_LIVE_TRIAGE_LLM=1 PYTHONPATH=. pytest -q \
      skills_orchestrator/triage_skill/tests/integration/test_triage_extraction_set1.py -s
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

PROJECT_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(PROJECT_ROOT))

from schemas.v9_triage_schema import TriageIndicators
from skills_orchestrator.triage_skill.scripts.triage_resolver import resolve_triage_agents
from utils.llm_factory import get_subagent_client_langchain

SET1_DIR = PROJECT_ROOT / "patient_input" / "Set-1"
TRIAGE_SKILL_MD = PROJECT_ROOT / "skills_orchestrator" / "triage_skill" / "SKILL.md"

# Ground truth from clinical review (same as unit test)
# Focus on the most safety-critical assertions
CASE_EXPECTATIONS = {
    "640880": {
        "must_include_agents": ["imaging-specialist", "radiation-oncology-specialist", "primary-oncology-specialist"],
        "must_exclude_agents": ["neurosurgery-specialist"],  # no midline shift
        "critical_flags": {"has_cns_metastases": True, "primary_tumor_known": True, "has_mass_effect_or_hydrocephalus": False},
    },
    "612908": {
        "must_include_agents": ["imaging-specialist", "radiation-oncology-specialist", "neurosurgery-specialist", "primary-oncology-specialist"],
        "must_exclude_agents": [],
        "critical_flags": {"has_cns_metastases": True, "has_mass_effect_or_hydrocephalus": True},  # 左侧脑室受压变形, 中线轻度右偏
    },
    "605525": {
        "must_include_agents": ["imaging-specialist", "radiation-oncology-specialist", "neurosurgery-specialist", "primary-oncology-specialist", "molecular-pathology-specialist"],
        "must_exclude_agents": [],
        "critical_flags": {"has_cns_metastases": True, "has_mass_effect_or_hydrocephalus": True, "has_known_actionable_biomarker": True},  # KRAS G12V, 中线结构右移
    },
    "665548": {
        "must_include_agents": ["imaging-specialist", "radiation-oncology-specialist", "neurosurgery-specialist", "primary-oncology-specialist"],
        "must_exclude_agents": [],
        "critical_flags": {"has_cns_metastases": True, "has_mass_effect_or_hydrocephalus": True},  # 四脑室受压变形
    },
    "638114": {
        "must_include_agents": ["imaging-specialist", "radiation-oncology-specialist", "molecular-pathology-specialist"],
        "must_exclude_agents": ["neurosurgery-specialist"],
        "critical_flags": {"has_cns_metastases": True, "has_known_actionable_biomarker": True},  # EGFR
    },
}


def _patient_text(case_id: str) -> str:
    return (SET1_DIR / f"patient_{case_id}_input.txt").read_text(encoding="utf-8")


def _run_triage_llm(case_id: str) -> TriageIndicators:
    if os.environ.get("RUN_LIVE_TRIAGE_LLM") != "1":
        pytest.skip("Set RUN_LIVE_TRIAGE_LLM=1 to run live triage extraction checks.")

    skill_prompt = TRIAGE_SKILL_MD.read_text(encoding="utf-8")
    patient_text = _patient_text(case_id)

    llm = get_subagent_client_langchain().with_structured_output(TriageIndicators)
    return llm.invoke([
        SystemMessage(content=skill_prompt),
        HumanMessage(content=f"PATIENT RECORD (Case {case_id}):\n\n{patient_text}"),
    ])


@pytest.mark.parametrize(
    "case_id",
    list(CASE_EXPECTATIONS.keys()),
    ids=[f"Set1-{c}" for c in CASE_EXPECTATIONS.keys()],
)
def test_live_triage_extraction_routes_correctly(case_id: str):
    """LLM extracts TriageIndicators from Set-1 text → resolver produces correct SA set."""
    indicators = _run_triage_llm(case_id)
    expected = CASE_EXPECTATIONS[case_id]

    # Check critical flags that have safety implications
    for flag_name, expected_value in expected["critical_flags"].items():
        actual = getattr(indicators, flag_name)
        assert actual == expected_value, (
            f"Case {case_id}: {flag_name} expected {expected_value}, got {actual}. "
            f"Full indicators: {indicators.model_dump()}"
        )

    # Check resolver routing
    flags_dict = indicators.model_dump()
    agents = resolve_triage_agents(flags_dict)

    for agent in expected["must_include_agents"]:
        assert agent in agents, (
            f"Case {case_id}: {agent} must be included but got {agents}. "
            f"Indicators: {indicators.model_dump()}"
        )

    for agent in expected["must_exclude_agents"]:
        assert agent not in agents, (
            f"Case {case_id}: {agent} must NOT be included but got {agents}. "
            f"Indicators: {indicators.model_dump()}"
        )
