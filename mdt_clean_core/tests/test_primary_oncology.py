import json
from pathlib import Path

import httpx
import pytest

from mdt_clean_core import Environment, runner
from mdt_clean_core import primary_oncology as oncology
from mdt_clean_core.imaging_provider import BASE_URL, Boyue


FIXTURE = Path(__file__).with_name("fixtures") / "synthetic_oncology.json"
MODEL = "deepseek-v4-pro"


@pytest.mark.parametrize("group", ("A", "D"))
def test_oncology_request_and_evidence_binding(tmp_path, monkeypatch, group):
    monkeypatch.setenv("BOYU_API_BASE", BASE_URL)
    monkeypatch.setenv("BOYU_API_KEY", "test-credential")
    view = Environment(FIXTURE).model_input()
    patient = view["patient_sources"][0]["source"]
    evidence = [row["source"] for row in view["medical_evidence"]]
    entries = {section: f"病例 [{patient}]，研究 [{evidence[0]}]。" for section in oncology.SECTIONS}
    if group == "D":
        entries["uncertainty"] += f"仅题录 [{evidence[1]}]，外部 [E99-fake]。"
    sent = []

    def handler(request):
        body = json.loads(request.content)
        sent.append(body)
        assert body["model"] == MODEL
        assert body["thinking"] == {"type": "enabled"}
        assert body["max_tokens"] == 7600
        system, initial = body["messages"][:2]
        assert system["content"].startswith(oncology.PROMPT.read_text("utf-8").rstrip())
        assert all(label in system["content"] for label in oncology.SECTIONS.values())
        assert json.loads(initial["content"])["patient_sources"] == view["patient_sources"]
        if group == "D":
            assert {tool["function"]["name"] for tool in body["tools"]} == {"read_evidence"}
            assert json.loads(initial["content"])["medical_evidence"] == view["medical_evidence"]
            if len(sent) == 1:
                message = {"role": "assistant", "content": None, "reasoning_content": "需要核对原文",
                           "tool_calls": [
                               {"id": "search-1", "type": "function", "function": {
                                   "name": "search_evidence", "arguments": '{"query":"SEAFOLD"}'}},
                               {"id": "read-1", "type": "function", "function": {
                                   "name": "read_evidence", "arguments": json.dumps({"source": evidence[0]})}},
                           ]}
                return httpx.Response(200, json={"model": MODEL, "choices": [
                    {"finish_reason": "tool_calls", "message": message}]})
            assert body["messages"][2]["reasoning_content"] == "需要核对原文"
            assert json.loads(body["messages"][3]["content"]) == {"error": "tool_not_available"}
            assert "暂停和再启人群未纳入" in json.loads(body["messages"][4]["content"])["text"]
            text = json.dumps(entries)
        else:
            assert "tools" not in body
            delivered = json.loads(initial["content"])["medical_evidence"]
            assert [part["source"] for part in delivered] == evidence
            assert all(part["text"] for part in delivered)
            text = "\n\n".join(f"## {label}\n\n{entries[key]}" for key, label in oncology.SECTIONS.items())
        return httpx.Response(200, json={"model": MODEL, "choices": [
            {"finish_reason": "stop", "message": {"role": "assistant", "content": text}}]})

    out = tmp_path / "run"
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = oncology.run_primary_oncology(
            FIXTURE, out, group=group, prompt=oncology.PROMPT.read_text("utf-8"), provider=Boyue(client),
            model=MODEL, thinking="enabled", max_tokens=7600, max_turns=3,
        )
    assert result["status"] == "returned"
    assert result["sections"] == entries
    assert result["source_check_passed"] == (group == "A")
    assert result["visible_sources"] == sorted([patient, *evidence] if group == "A" else [patient, evidence[0]])
    assert result["citations"][1]["status"] == "bound"
    if group == "D":
        assert result["citations"][2:] == [
            {"source": evidence[1], "status": "unavailable"}, {"source": "E99-fake", "status": "unavailable"}]
    assert len(sent) == (1 if group == "A" else 2)
    assert (out / "analysis.md").read_text("utf-8").startswith("**REQUIRES CLINICAL REVIEW**")
    receipt = json.loads((out / "environment.json").read_bytes())
    assert Environment(FIXTURE).replay(receipt) == receipt
    with pytest.raises(KeyError):
        Environment(FIXTURE).binding(evidence[0])


def test_configured_turn_limit_keeps_tool_calls_in_original_response(tmp_path, monkeypatch):
    monkeypatch.setenv("BOYU_API_BASE", BASE_URL)
    monkeypatch.setenv("BOYU_API_KEY", "test-credential")
    evidence = Environment(FIXTURE).model_input()["medical_evidence"][0]["source"]
    calls = [{"id": "not-executed", "type": "function", "function": {
        "name": "read_evidence", "arguments": json.dumps({"source": evidence})}}]
    envelope = {"model": MODEL, "choices": [{"finish_reason": "tool_calls",
                                           "message": {"content": None, "tool_calls": calls}}]}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=envelope))
    out = tmp_path / "run"
    with httpx.Client(transport=transport) as client:
        result = oncology.run_primary_oncology(FIXTURE, out, group="D", prompt="测试", provider=Boyue(client),
                                               model=MODEL, max_turns=1)
    trace = [json.loads(line) for line in (out / "trace.jsonl").read_text("utf-8").splitlines()]
    assert [event["event"] for event in trace] == ["request", "response"]
    assert json.loads(trace[-1]["body"]) == envelope
    assert result["status"] == "tool_turn_limit"
    assert evidence not in result["visible_sources"]
    assert not (out / "analysis.md").exists()


def test_link_destinations_do_not_confer_citation_credit():
    env = Environment(FIXTURE)
    patient = env.model_input()["patient_sources"][0]["source"]
    hidden = f"[病例](#local/[{patient}])。"
    assert runner.citation_checks(env, hidden, {patient}) == []
    checks = runner.citation_checks(env, f"{hidden} 病例原文 [{patient}]。", {patient})
    assert [(row["source"], row["status"]) for row in checks] == [(patient, "bound")]
    checks = runner.citation_checks(env, "另一来源 [E99-**fake**]。", {patient})
    assert checks == [{"source": "E99-fake", "status": "unavailable"}]


def test_even_backslashes_do_not_hide_a_citation_adjacent_to_html():
    env = Environment(FIXTURE)
    patient = env.model_input()["patient_sources"][0]["source"]
    body = runner.markdown_text(f"病历 [{patient}]\n\n" + r"证据 [E99-fake] \\<span hidden>文字</span>")
    checks = runner.citation_checks(env, body, {patient})
    assert [(row["source"], row["status"]) for row in checks] == [
        (patient, "bound"), ("E99-fake", "unavailable"),
    ]


def test_tortoise_shell_brackets_from_live_reply_bind_exact_sources():
    env = Environment(FIXTURE)
    view = env.model_input()
    patient = view["patient_sources"][0]["source"]
    evidence = view["medical_evidence"][0]["source"]
    checks = runner.citation_checks(env, f"病历〔{patient}〕与未读证据〔{evidence}〕。", {patient})
    assert [(row["source"], row["status"]) for row in checks] == [
        (patient, "bound"), (evidence, "unavailable"),
    ]
    malformed = f"E99-fake 〔{patient}〕"
    assert runner.citation_checks(env, f"[{malformed}]", {patient}) == [
        {"source": malformed, "status": "unavailable"},
    ]


def test_citations_follow_rendered_section_boundaries(tmp_path, monkeypatch):
    monkeypatch.setenv("BOYU_API_BASE", BASE_URL)
    monkeypatch.setenv("BOYU_API_KEY", "test-credential")
    patient = Environment(FIXTURE).model_input()["patient_sources"][0]["source"]
    sections = dict.fromkeys(oncology.SECTIONS, "会诊正文")
    sections["treatment_exposure"] = f"病例 [{patient}]。"
    sections["disease_response"] = "[说明]("
    sections["therapeutic_options"] = "#local/[E99-fake])"
    sections["clinical_conditions"] = "<span hidden>危险条件</span>"
    envelope = {"model": MODEL, "choices": [{"finish_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(sections)}}]}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=envelope))
    out = tmp_path / "run"
    with httpx.Client(transport=transport) as client:
        result = oncology.run_primary_oncology(FIXTURE, out, group="D", prompt="测试", provider=Boyue(client), model=MODEL)
    assert not result["source_check_passed"]
    assert result["citations"][-1] == {"source": "E99-fake", "status": "unavailable"}
    assert "&lt;span hidden>危险条件&lt;/span>" in (out / "analysis.md").read_text("utf-8")


@pytest.mark.parametrize("option", ("archived_snapshot", "allow_evidence_search"))
def test_python_opt_ins_require_booleans(tmp_path, option):
    output = tmp_path / "run"
    with pytest.raises(ValueError, match="显式使用布尔值"):
        oncology.run_primary_oncology(FIXTURE, output, group="D", prompt="测试", provider=None, **{option: "false"})
    assert not output.exists()
