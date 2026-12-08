import hashlib
import json
from pathlib import Path
import stat

import httpx
import pytest

from mdt_clean_core import Environment
from mdt_clean_core import imaging
from mdt_clean_core.imaging_provider import BASE_URL, Boyue


FIXTURE = Path(__file__).with_name("fixtures") / "synthetic_consultation.json"
MODEL = imaging.DEFAULT_MODEL


def completion(*, text=None, calls=None, finish="stop", model=MODEL):
    message = {"role": "assistant", "content": text}
    if calls is not None:
        message.update(tool_calls=calls, reasoning_content="继续核对证据")
    return httpx.Response(200, json={"id": "test-completion", "model": model,
                                     "choices": [{"finish_reason": finish, "message": message}],
                                     "usage": {"prompt_tokens": 10, "completion_tokens": 2}},
                          headers={"x-request-id": "test-gateway"})


def tool(name, args, identifier):
    return {"id": identifier, "type": "function", "function": {"name": name, "arguments": args}}


@pytest.fixture
def client_factory(monkeypatch):
    monkeypatch.setenv("BOYU_API_BASE", BASE_URL + "/")
    monkeypatch.setenv("BOYU_API_KEY", "test-credential")
    return lambda handler: httpx.Client(transport=httpx.MockTransport(handler))


def run(tmp_path, client_factory, handler, group="D", manifest=FIXTURE):
    output = tmp_path / "run"
    with client_factory(handler) as client:
        result = imaging.run_imaging(manifest, output, group=group, prompt=imaging.PROMPT.read_text("utf-8"),
                                     model=MODEL, provider=Boyue(client))
    trace = [json.loads(line) for line in (output / "trace.jsonl").read_text("utf-8").splitlines()]
    return output, result, trace


def test_tools_only_bind_the_evidence_actually_seen(tmp_path, client_factory):
    initial = Environment(FIXTURE).model_input()
    patient = initial["patient_sources"][0]["source"]
    evidence = initial["medical_evidence"][0]["source"]
    sent = []

    def handler(request):
        sent.append(request.content.decode("utf-8"))
        body = json.loads(request.content)
        assert str(request.url) == BASE_URL + "/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-credential"
        assert {item["function"]["name"] for item in body["tools"]} == {"search_evidence", "read_evidence"}
        assert json.loads(body["messages"][1]["content"]) == initial
        if len(sent) == 1:
            return completion(finish="tool_calls", calls=[
                tool("read_patient", json.dumps({"source": patient}), "wrong_tool"),
                tool("read_evidence", json.dumps({"source": patient}), "wrong_namespace"),
                tool("read_evidence", '{"source": "one", "source": "two"}', "malformed"),
                tool("search_evidence", '{"query": "field map"}', "search"),
            ])
        messages = body["messages"]
        assert messages[2]["reasoning_content"] == "继续核对证据"
        assert [json.loads(msg["content"]).get("error") for msg in messages[3:7]] == [
            "tool_not_available", "source_not_available", "invalid_tool_arguments", None,
        ]
        assert json.loads(messages[6]["content"])["matches"][0]["source"] == evidence
        return completion(text=json.dumps({key: f"原文来自 [{patient}]。证据 [{evidence}]。未知 [E99-fake]。"
                                          for key in imaging.SECTIONS}, ensure_ascii=False))

    output, result, trace = run(tmp_path, client_factory, handler)
    assert result["status"] == "returned"
    assert result["sections"] is not None
    assert [(c["source"], c["status"]) for c in result["citations"]] == [
        (patient, "bound"), (evidence, "unavailable"), ("E99-fake", "unavailable"),
    ]
    assert result["visible_sources"] == [patient]
    assert [event["body"] for event in trace if event["event"] == "request"] == sent
    assert all("test-credential" not in json.dumps(event) for event in trace)
    assert (output / "analysis.md").read_text("utf-8").startswith("**REQUIRES CLINICAL REVIEW**")
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert stat.S_IMODE((output / "trace.jsonl").stat().st_mode) == 0o600


@pytest.mark.parametrize("group", ("A", "C"))
def test_staged_and_tool_read_full_text_are_bound(tmp_path, client_factory, group):
    initial = Environment(FIXTURE).model_input()
    source = initial["medical_evidence"][0]["source"]

    def handler(request):
        body = json.loads(request.content)
        view = json.loads(body["messages"][1]["content"])
        assert view["patient_sources"] == initial["patient_sources"]
        if group == "A":
            assert "tools" not in body
            evidence = view["medical_evidence"][0]
        elif len(body["messages"]) == 2:
            assert view["medical_evidence"] == initial["medical_evidence"]
            return completion(finish="tool_calls", calls=[tool("read_evidence", json.dumps({"source": source}), "read")])
        else:
            evidence = json.loads(body["messages"][-1]["content"])
        assert evidence["source"] == source
        assert "prior field map" in evidence["text"]
        return completion(text="\n\n".join(f"## {label}\n文字 [{source}]。" for label in imaging.SECTIONS.values()))

    output, result, _ = run(tmp_path, client_factory, handler, group=group)
    assert result["status"] == "returned"
    assert result["sections"].keys() == imaging.SECTIONS.keys()
    assert result["citations"][0]["status"] == "bound"
    receipt = json.loads((output / "environment.json").read_bytes())
    assert Environment(FIXTURE).replay(receipt) == receipt
    assert not Environment(FIXTURE).model_input()["medical_evidence"][0].get("text")
    with pytest.raises(KeyError):
        Environment(FIXTURE).binding(source)


def test_retry_keeps_exact_body_and_truncated_reply(tmp_path, client_factory, monkeypatch):
    monkeypatch.setattr("mdt_clean_core.imaging_provider.time.sleep", lambda _: None)
    bodies = []

    def handler(request):
        bodies.append(request.content)
        if len(bodies) == 1:
            return httpx.Response(503, headers={"Retry-After": "0"}, text="temporary upstream failure")
        return completion(finish="length", text='{"observation":"原答保留"')

    output, result, trace = run(tmp_path, client_factory, handler, group="B")
    assert bodies[0] == bodies[1]
    assert result["status"] == "incomplete_reply"
    assert result["sections"] is None
    assert '"原答保留"' in (output / "analysis.md").read_text("utf-8")
    assert trace[2]["duplicate_possible"]
    assert trace[3]["completion_id"] == "test-completion"
    assert trace[3]["gateway_request_id"] == "test-gateway"
    assert trace[3]["usage"]["prompt_tokens"] == 10


def test_tool_result_without_followup_response_does_not_bind(tmp_path, client_factory):
    env = Environment(FIXTURE)
    source = env.model_input()["medical_evidence"][0]["source"]

    def handler(request):
        if len(json.loads(request.content)["messages"]) == 2:
            return completion(finish="tool_calls", calls=[tool("read_evidence", json.dumps({"source": source}), "read")])
        raise httpx.ReadTimeout("outcome unknown", request=request)

    output, result, trace = run(tmp_path, client_factory, handler)
    assert result["status"] == "outcome_unknown"
    assert source not in result["visible_sources"]
    assert not (output / "analysis.md").exists()
    assert len([event for event in trace if event["event"] == "request"]) == 2


def test_another_consultation_handle_cannot_be_read(tmp_path, client_factory):
    alien = Environment(FIXTURE).model_input()["medical_evidence"][0]["source"]
    manifest = json.loads(FIXTURE.read_bytes())
    manifest["consultation"] = "another-synthetic-consultation"
    for row in manifest["patient_sources"] + manifest["evidence_sources"]:
        row["path"] = str((FIXTURE.parent / row["path"]).resolve())
        assert hashlib.sha256(Path(row["path"]).read_bytes()).hexdigest() == row["sha256"]
    path = tmp_path / "other.json"
    path.write_text(json.dumps(manifest), "utf-8")

    def handler(request):
        messages = json.loads(request.content)["messages"]
        if len(messages) == 2:
            return completion(finish="tool_calls", calls=[tool("read_evidence", json.dumps({"source": alien}), "stale")])
        assert json.loads(messages[-1]["content"]) == {"error": "source_not_available"}
        return completion(text=f"[{alien}]")

    _, result, _ = run(tmp_path, client_factory, handler, manifest=path)
    assert result["citations"] == [{"source": alien, "status": "unavailable"}]


def test_partial_response_is_saved_with_gateway_identity(tmp_path, client_factory):
    class Interrupted(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"choices":['
            raise httpx.ReadError("interrupted")

    def handler(request):
        return httpx.Response(200, headers={"x-request-id": "known"}, stream=Interrupted())

    output, result, trace = run(tmp_path, client_factory, handler)
    assert result["status"] == "outcome_unknown"
    assert not (output / "analysis.md").exists()
    assert len(trace) == 2
    response = trace[-1]
    assert response["body"] == '{"choices":[' and response["partial_body"]
    assert response["http_status"] == 200 and response["gateway_request_id"] == "known"


def test_invalid_inner_json_and_tool_arguments_preserve_raw_replies(tmp_path, client_factory):
    invalid_text = json.dumps(dict.fromkeys(imaging.SECTIONS, "\ud800"))

    def handler(request):
        messages = json.loads(request.content)["messages"]
        if len(messages) == 2:
            return completion(finish="tool_calls", calls=[
                {**tool("search_evidence", '{"query":"\\ud800"}', "bad"), "index": 0},
            ])
        assert "index" not in messages[2]["tool_calls"][0]
        assert json.loads(messages[-1]["content"]) == {"error": "invalid_tool_arguments"}
        return completion(text=invalid_text)

    output, result, trace = run(tmp_path, client_factory, handler)
    assert result["sections"] is None and result["status"] == "returned"
    assert invalid_text in (output / "analysis.md").read_text("utf-8")
    assert json.loads(trace[-1]["body"])["choices"][0]["message"]["content"] == invalid_text


def test_visible_chinese_brackets_bind_same_patient(tmp_path, client_factory):
    patient = Environment(FIXTURE).model_input()["patient_sources"][0]["source"]
    text = f"前言 <!-- [E999-invented] -->\n" + "\n\n".join(
        f"## {label}\n原文 【{patient}】。" for label in imaging.SECTIONS.values())
    _, result, _ = run(tmp_path, client_factory, lambda _: completion(text=text), group="C")
    assert result["source_check_passed"]
    assert [row["source"] for row in result["citations"]] == [patient]


def test_rendering_and_citation_checks_share_the_same_visible_fields(tmp_path, client_factory):
    patient = Environment(FIXTURE).model_input()["patient_sources"][0]["source"]
    sections = dict.fromkeys(imaging.SECTIONS, "研究正文")
    sections["observation"] = f"[{patient}]\n\n```\n<!--"
    sections["interpretation"] = "另一项表述 ［ E99-fake］"
    output, result, _ = run(tmp_path, client_factory, lambda _: completion(text=json.dumps(sections)))
    report = (output / "analysis.md").read_text("utf-8")
    assert "<!--" not in report and "\n\\```" in report
    assert "［ E99-fake］" in report
    assert result["sections"] == sections and not result["source_check_passed"]
    assert result["citations"][-1] == {"source": "E99-fake", "status": "unavailable"}


@pytest.mark.parametrize("group", ("C", "D"))
def test_reference_link_definition_is_not_a_citation(tmp_path, client_factory, group):
    patient = Environment(FIXTURE).model_input()["patient_sources"][0]["source"]
    sections = dict.fromkeys(imaging.SECTIONS, "研究正文")
    definitions = [f"{prefix}[{patient}]: /synthetic-placeholder" for prefix in ("", "> ", "- ", "> 1. ")]
    sections["observation"] = "\n\n".join([sections["observation"], *definitions])
    if group == "D":
        text = json.dumps(sections)
    else:
        text = "\n\n".join(f"## {label}\n\n{sections[key]}" for key, label in imaging.SECTIONS.items())

    output, result, trace = run(tmp_path, client_factory, lambda _: completion(text=text), group=group)
    assert result["status"] == "returned" and result["sections"] is not None
    assert result["citations"] == [] and not result["source_check_passed"]
    assert "/synthetic-placeholder" not in (output / "analysis.md").read_text("utf-8")
    assert json.loads(trace[-1]["body"])["choices"][0]["message"]["content"] == text


def test_blank_historical_cutoff_requires_archive_choice(tmp_path):
    manifest = json.loads(FIXTURE.read_bytes())
    manifest["knowledge_cutoff"] = None
    for row in manifest["patient_sources"] + manifest["evidence_sources"]:
        row["path"] = str((FIXTURE.parent / row["path"]).resolve())
    case = tmp_path / "archive.json"
    case.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="归档快照"):
        imaging.run_imaging(case, tmp_path / "run", group="D", prompt="synthetic", model=MODEL, provider=None)
    assert not (tmp_path / "run").exists()
