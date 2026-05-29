from pathlib import Path

from core.sa_configs import get_sa_config


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _tool_names(agent_name: str) -> set[str]:
    return {getattr(tool, "name", "") for tool in get_sa_config(agent_name).get("tools", [])}


def test_neurosurgery_receives_perioperative_and_interaction_tools():
    names = _tool_names("neurosurgery-specialist")

    assert "search_evidence" in names
    assert "fetch_evidence_passage" in names
    assert "perioperative_safety_skill" in names
    assert "drug_interaction_skill" in names


def test_drug_safety_skill_docs_use_registered_tools_not_execute():
    for relative_path, expected_tool in [
        ("skills/perioperative_safety_skill/SKILL.md", "perioperative_safety_skill"),
        ("skills/drug_interaction_skill/SKILL.md", "drug_interaction_skill"),
        ("skills/cns_drug_db_skill/SKILL.md", "cns_drug_db_skill"),
    ]:
        text = (PROJECT_ROOT / relative_path).read_text(encoding="utf-8")
        assert 'allowed_tools: ["execute"]' not in text
        assert f'allowed_tools: ["{expected_tool}"]' in text
