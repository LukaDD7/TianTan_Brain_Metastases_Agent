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
        assert f'"{expected_tool}"' in text


def _tool_schema(agent_name: str, tool_name: str) -> dict:
    tool = next(tool for tool in get_sa_config(agent_name)["tools"] if tool.name == tool_name)
    return tool.args_schema.model_json_schema()


def test_agent_drug_safety_schemas_have_one_required_canonical_form():
    interaction = _tool_schema("oncology-pharmacy-specialist", "drug_interaction_skill")
    assert set(interaction["properties"]) == {"drug_a", "drug_b"}
    assert set(interaction["required"]) == {"drug_a", "drug_b"}

    periop = _tool_schema("neurosurgery-specialist", "perioperative_safety_skill")
    assert set(periop["properties"]) == {"drug_name", "procedure_type"}
    assert periop["required"] == ["drug_name"]
    assert periop["properties"]["procedure_type"]["default"] == "craniotomy"


def test_agent_oncokb_schema_hides_replay_and_endpoint_repair_parameters():
    for agent_name in ("primary-oncology-specialist", "molecular-pathology-specialist"):
        schema = _tool_schema(agent_name, "oncokb_query_skill")
        assert set(schema["properties"]) == {"gene", "alteration", "tumor_type"}
        assert set(schema["required"]) == {"gene", "alteration", "tumor_type"}
        assert "hugoSymbol" in schema["properties"]["gene"]["description"]
        assert "tumorType" in schema["properties"]["tumor_type"]["description"]
