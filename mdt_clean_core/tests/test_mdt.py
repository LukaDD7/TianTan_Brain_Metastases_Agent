from base64 import b64decode
import json
from pathlib import Path
from threading import Barrier

import httpx
import pytest

from mdt_clean_core import Environment
from mdt_clean_core.imaging_provider import BASE_URL, Boyue
from mdt_clean_core.mdt import STAGES, replay_mdt, run_mdt, runtime_failure
from mdt_clean_core.runner import MARKDOWN, input_view, messages_for, section_delivery, section_markdown, specialist_view
from mdt_clean_core.sources import sha256
from mdt_clean_core.specialist import HEADINGS_PHRASE, SOURCE_GUIDANCE, Inference, ROLE_NAMES, SECTIONS, run_specialist


FIXTURE = Path(__file__).with_name("fixtures") / "synthetic_oncology.json"
CONDITION = "核实实际暴露、复查肝功能并经药学校核后才讨论给药。"


def test_system_preserves_partial_work_without_inheriting_sources(tmp_path, monkeypatch):
    monkeypatch.setenv("BOYU_API_BASE", BASE_URL)
    monkeypatch.setenv("BOYU_API_KEY", "test-credential")
    view = Environment(FIXTURE).model_input()
    patient = view["patient_sources"][0]["source"]
    evidence = view["medical_evidence"][0]["source"]
    role_prompts = {
        role: (Path(__file__).parents[1] / f"{role}_prompt.md").read_text(encoding="utf-8")
        for role in ROLE_NAMES
    }
    stage_barriers = {role: barrier for stage in STAGES if len(stage) > 1
                      for barrier in [Barrier(len(stage), timeout=5)] for role in stage}
    sent = {}

    def handler(request):
        body = json.loads(request.content)
        system, user, *tools = body["messages"]
        role = next(role for role, prompt in role_prompts.items()
                    if system["content"].splitlines()[0] == prompt.splitlines()[0])
        data = json.loads(user["content"])
        assert system == messages_for(
            data, role_prompts[role].rstrip() + "\n\n" + SOURCE_GUIDANCE, True, SECTIONS[role],
            headings_phrase=HEADINGS_PHRASE,
        )[0]
        assert data["patient_sources"] == view["patient_sources"]
        assert data["medical_evidence"] == view["medical_evidence"]
        assert "path" not in data["patient_sources"][0]
        if not tools:
            sent[role] = data
            if role in stage_barriers:
                stage_barriers[role].wait()
        if role == "radiation":
            return httpx.Response(400, json={"error": "synthetic failure"})
        if role == "imaging" and not tools:
            call = {"id": "read", "type": "function", "function": {
                "name": "read_evidence", "arguments": json.dumps({"source": evidence})}}
            return httpx.Response(200, json={"model": body["model"], "choices": [
                {"finish_reason": "tool_calls", "message": {"tool_calls": [call]}}]})
        sections = {key: f"合成研究正文 [{patient}]。" for key in SECTIONS[role]}
        if role == "imaging":
            assert json.loads(tools[-1]["content"])["source"] == evidence
            sections["interpretation"] += f" 已读 [{evidence}]。"
        elif role == "neurosurgery":
            sections["assessment"] += f" 未读 [{evidence}] 或未知 [E99-fake]。"
            sections["conditions"] = ["格式错误"]
            sections["extra"] = "原答其他文字"
        elif role == "oncology_pharmacy":
            sections["safety"] += CONDITION
        elif role == "chair":
            assert body["model"] == "other-model" and body["thinking"] == {"type": "enabled"}
            assert body["max_tokens"] == 10000
            sections["sequence"] += CONDITION
        raw = json.dumps(sections, ensure_ascii=False)
        if role == "molecular_pathology":
            raw = "```json\n" + raw + "\n```"
        return httpx.Response(200, json={"model": body["model"], "choices": [
            {"finish_reason": "stop", "message": {"content": raw}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 6, "prompt_cache_hit_tokens": 0}})

    output = tmp_path / "consultation"
    settings = Inference(format="json", evidence="catalog")
    chair = Inference(model="other-model", thinking="enabled", max_tokens=10000, format="json", evidence="catalog")
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        summary = run_mdt(FIXTURE, output, provider=Boyue(client), inference=settings, chair_inference=chair)

    def result(role):
        return json.loads((output / role / "result.json").read_bytes())

    assert all(sent[role]["specialist_opinions"] == [] for role in STAGES[0])
    for index, stage in enumerate(STAGES[1:], 1):
        expected = [ROLE_NAMES[role] for prior in STAGES[:index] for role in prior]
        for role in stage:
            assert [opinion["role"] for opinion in sent[role]["specialist_opinions"]] == expected
    neurosurgery = result("neurosurgery")
    assert neurosurgery["sections"]["options"] == f"合成研究正文 [{patient}]。"
    assert neurosurgery["missing_sections"] == ["conditions"]
    assert [(c["source"], c["status"]) for c in neurosurgery["citations"]] == [
        (patient, "bound"), (evidence, "unavailable"), ("E99-fake", "unavailable")]
    assert evidence in result("imaging")["visible_sources"] and evidence not in neurosurgery["visible_sources"]
    assert summary["roles"]["neurosurgery"]["delivery"] == "partial"
    assert summary["roles"]["radiation"]["delivery"] == "missing"
    assert summary["roles"]["molecular_pathology"]["delivery"] == "complete"
    assert "outer_json_fence_removed" in (output / "molecular_pathology" / "trace.jsonl").read_text()
    chair_view = {row["role"]: row for row in sent["chair"]["specialist_opinions"]}
    assert CONDITION in chair_view["肿瘤药学"]["sections"]["方案安全与给药条件"]
    assert chair_view["放射肿瘤科"]["sections"] == {}
    assert "来源待核" in chair_view["神经外科"]["delivery"]
    summary_metrics = result("imaging")["metrics"]
    assert summary_metrics["requests"] == 2 and summary_metrics["first_input_tokens"] is None
    assert summary_metrics["input_tokens"] == {"tokens": 12, "reported_attempts": 1}
    assert summary_metrics["cached_input_tokens"] == {"tokens": 0, "reported_attempts": 1}
    report = (output / "report.md").read_text()
    assert report.count("独立评估") == 6 and CONDITION in report
    assert "报告不完整" in report and "尚未完成正式 Evidence Auditor 审核" in report
    assert "[影像科](imaging/result.json)" in report and f"神经外科 · {evidence}" in report
    assert replay_mdt(FIXTURE, output)["environment_replays"] == 7
    imaging = output / "imaging"
    imaging_trace = imaging / "trace.jsonl"
    original_imaging_trace = imaging_trace.read_bytes()
    rows = [json.loads(line) for line in original_imaging_trace.splitlines()]
    request = next(row for row in rows if row["event"] == "request" and row["turn"] == 2)
    original_body = request["body"]
    body = json.loads(original_body)
    tool_text = json.loads(body["messages"][-1]["content"])
    tool_text["text"] = "工具消息被错误替换"
    body["messages"][-1]["content"] = json.dumps(tool_text)
    request["body"] = json.dumps(body)
    prior_digest = summary["roles"]["imaging"]["artifacts"]["trace.jsonl"]

    def check_altered_trace(events, error):
        imaging_trace.write_text("\n".join(map(json.dumps, events)) + "\n")
        summary["roles"]["imaging"]["artifacts"]["trace.jsonl"] = sha256(imaging_trace.read_bytes())
        (output / "system.json").write_text(json.dumps(summary))
        with pytest.raises(ValueError, match=error):
            replay_mdt(FIXTURE, output)

    check_altered_trace(rows, "does not match rebuilt request")
    body = json.loads(original_body)
    body["messages"][2]["tool_calls"][0]["id"] = "wrong-id"
    request["body"] = json.dumps(body)
    check_altered_trace(rows, "does not match rebuilt request")
    request["body"] = original_body
    check_altered_trace([row for row in rows if row["event"] != "response"], "does not match rebuilt request")
    imaging_trace.write_bytes(original_imaging_trace)
    summary["roles"]["imaging"]["artifacts"]["trace.jsonl"] = prior_digest
    (output / "system.json").write_text(json.dumps(summary))
    original_receipt = (imaging / "environment.json").read_bytes()
    (imaging / "environment.json").write_bytes((output / "chair" / "environment.json").read_bytes())
    with pytest.raises(ValueError, match="专科回执"):
        replay_mdt(FIXTURE, output)
    (imaging / "environment.json").write_bytes(original_receipt)
    chair_trace = output / "chair" / "trace.jsonl"
    original_trace = chair_trace.read_bytes()
    chair_trace.unlink()
    with pytest.raises(FileNotFoundError):
        replay_mdt(FIXTURE, output)
    rows = original_trace.decode().splitlines()
    request = json.loads(rows[0])
    body = json.loads(request["body"])
    user = json.loads(body["messages"][1]["content"])
    user["specialist_opinions"] = []
    body["messages"][1]["content"] = json.dumps(user)
    request["body"] = json.dumps(body)
    chair_trace.write_text("\n".join([json.dumps(request), *rows[1:]]) + "\n")
    summary["roles"]["chair"]["artifacts"]["trace.jsonl"] = sha256(chair_trace.read_bytes())
    (output / "system.json").write_text(json.dumps(summary))
    with pytest.raises(ValueError, match="首发资料或意见交接"):
        replay_mdt(FIXTURE, output)
    chair_trace.write_bytes(original_trace)
    (output / "neurosurgery" / "result.json").write_bytes((output / "radiation" / "result.json").read_bytes())
    with pytest.raises(ValueError, match="专科回执"):
        replay_mdt(FIXTURE, output)


def test_markdown_partial_delivery_and_ambiguous_json():
    labels = {"one": "观察", "two": "方案", "three": "条件"}
    text = "## 观察\n\n完整正文\n\n## 方案\n\n未知\n\n## 方案\n\n另有记录\n"
    assert section_delivery(text, False, labels) == ({"one": "完整正文"}, ["ambiguous_markdown_section"])
    wrapped = '```json\n{"one": "正文", "two": ["格式错误"], "bonus": "原答保留"}\n```'
    assert section_delivery(wrapped, True, labels) == (
        {"one": "正文"}, ["outer_json_fence_removed", "unexpected_json_fields"])
    assert section_delivery("原答说明\n" + wrapped, True, labels) == ({}, ["unparsed_json"])
    duplicated = '{"one": "观察正文", "two": "方案甲", "two": "方案乙", "three": "条件正文"}'
    assert section_delivery(duplicated, True, labels) == (
        {"one": "观察正文", "three": "条件正文"}, ["ambiguous_json_field"])
    fenced_heading = "## 观察\n\n见示例\n\n```md\n## 方案\n\n方案示例\n```\n\n## 条件\n\n条件正文"
    sections, issues = section_delivery(fenced_heading, False, labels)
    assert tuple(sections) == ("one", "three") and not issues
    empty_body = "## 观察\n\n完整正文\n\n## 方案\n\n### 小标题\n\n## 条件\n\n---"
    assert section_delivery(empty_body, False, labels) == ({"one": "完整正文"}, [])
    empty_json_body = '{"one": "观察正文", "two": "方案正文", "three": "<!-- 提示 -->\\n- - -"}'
    assert section_delivery(empty_json_body, True, labels) == ({"one": "观察正文", "two": "方案正文"}, [])
    placeholder = "## 观察\n\n…\n\n## 方案\n\n`[P1-b546a4b9]`\n\n## 条件\n\n```md\n---\n```"
    assert section_delivery(placeholder, False, labels) == ({}, [])
    assert section_delivery('{"one": "[P1-b546a4b9]", "two": "依据尚待核实。"}', True, labels) == (
        {"two": "依据尚待核实。"}, [])
    assert section_delivery('{"one": "**待补** [P1-b546a4b9]", "two": "TODO: "}', True, labels) == ({}, [])
    assert section_markdown("## 临床小节\n\n![说明](https://example.invalid/pixel)") == (
        "**临床小节**\n\n\n\\![说明](https://example.invalid/pixel)")


def test_preloaded_short_citations_and_exception_replay(tmp_path, monkeypatch):
    monkeypatch.setenv("BOYU_API_BASE", BASE_URL)
    monkeypatch.setenv("BOYU_API_KEY", "test-credential")
    original = input_view(Environment(FIXTURE), True)
    other_view, _ = specialist_view(Environment(FIXTURE.with_name("synthetic_consultation.json")), True)
    foreign = other_view["patient_sources"][0]["source"]
    headers = {role: (Path(__file__).parents[1] / f"{role}_prompt.md").read_text().splitlines()[0]
               for role in ROLE_NAMES}

    def handler(request):
        body = json.loads(request.content)
        system, user = body["messages"]
        role = next(role for role, title in headers.items() if title == system["content"].splitlines()[0])
        data = json.loads(user["content"])
        assert "tools" not in body
        assert all(foreign != row["source"] for row in data["patient_sources"])
        for group in ("patient_sources", "medical_evidence"):
            for row, source in zip(data[group], original[group], strict=True):
                assert row["text"] == source["text"]
                number, alias = row["source"].split("-", 1)
                assert len(alias) == 11 and f"{number}-{b64decode(alias + '=').hex()}" == source["source"]
        if role == "radiation":
            raise RuntimeError("synthetic exception after dispatch")
        patient = data["patient_sources"][0]["source"]
        evidence = data["medical_evidence"][0]["source"]
        text = f"合成研究正文 [{patient}] [{evidence}]。"
        if role == "primary_oncology":
            text += f"其他快照 [{foreign}]。"
        if role == "neurosurgery":
            assert any(foreign in str(item["sections"]) for item in data["specialist_opinions"])
        raw = "\n\n".join(f"## {label}\n\n{text}" for label in SECTIONS[role].values())
        return httpx.Response(200, json={"model": body["model"], "choices": [
            {"finish_reason": "stop", "message": {"content": raw}}]})

    output = tmp_path / "short-citations"
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        summary = run_mdt(FIXTURE, output, provider=Boyue(client), inference=Inference())
    result = json.loads((output / "primary_oncology" / "result.json").read_bytes())
    patient, evidence, unavailable = result["citations"]
    assert patient["binding"]["source"] == original["patient_sources"][0]["source"]
    assert evidence["binding"]["source"] == original["medical_evidence"][0]["source"]
    assert unavailable == {"source": foreign, "status": "unavailable"}
    assert summary["roles"]["neurosurgery"]["source_check_passed"]
    assert summary["roles"]["radiation"]["status"] == "runtime_error"
    report = (output / "report.md").read_text()
    assert f"`{evidence['source']}`" in report and "放射肿瘤科独立评估" in report
    replay = replay_mdt(FIXTURE, output)
    assert replay["environment_replays"] == 6 and replay["unreplayed_roles"] == ["radiation"]
    (output / "radiation" / "trace.jsonl").unlink()
    with pytest.raises(ValueError, match="异常角色的已留存材料"):
        replay_mdt(FIXTURE, output)


def test_focused_handoffs_and_selective_evidence_replay(tmp_path, monkeypatch):
    monkeypatch.setenv("BOYU_API_BASE", BASE_URL)
    monkeypatch.setenv("BOYU_API_KEY", "test-credential")
    view = Environment(FIXTURE).model_input()
    selected, on_demand, *_ = view["medical_evidence"]
    foreign = Environment(FIXTURE.with_name("synthetic_consultation.json")).model_input()["medical_evidence"][0]
    headers = {(Path(__file__).parents[1] / f"{role}_prompt.md").read_text().splitlines()[0]: role
               for role in ROLE_NAMES}
    sent = {}

    def handler(request):
        body = json.loads(request.content)
        system, user, *later = body["messages"]
        role = headers[system["content"].splitlines()[0]]
        data = json.loads(user["content"])
        patient = data["patient_sources"][0]["source"]
        evidence = data["medical_evidence"][0]["source"]
        if role == "imaging":
            assert body["model"] == "imaging-test"
            assert all("text" in item for item in data["medical_evidence"])
            assert "tools" not in body
        else:
            assert body["model"] == Inference.model
            assert data["patient_sources"] == view["patient_sources"]
            assert data["medical_evidence"][0]["text"]
            assert data["medical_evidence"][1:] == view["medical_evidence"][1:]
            assert [tool["function"]["name"] for tool in body["tools"]] == ["read_evidence"]
        if not later:
            sent[role] = data
        raw = f"合成研究正文 [{patient}] [{evidence}]。"
        if role == "neurosurgery" and not later:
            calls = [{"id": f"read-{index}", "type": "function", "function": {
                      "name": "read_evidence", "arguments": json.dumps({"source": item["source"]})}}
                     for index, item in enumerate((on_demand, foreign))]
            return httpx.Response(200, json={"model": body["model"], "choices": [
                {"finish_reason": "tool_calls", "message": {"tool_calls": calls}}]})
        if role == "neurosurgery":
            assert json.loads(later[-2]["content"])["source"] == on_demand["source"]
            assert json.loads(later[-1]["content"]) == {"error": "source_not_available"}
            raw += f" 已读 [{on_demand['source']}：所引原句]。"
        if role == "radiation":
            raw += f" 已读 [{evidence}: 所引原句]。"
            raw += f" 未读 [{on_demand['source']}：未收正文]，其他快照 [{foreign['source']}: 其他上下文]。"
        if role == "primary_oncology":
            raw += CONDITION
        reply = "\n\n".join(f"## {label}\n\n{raw}" for label in SECTIONS[role].values())
        return httpx.Response(200, json={"model": body["model"], "choices": [
            {"finish_reason": "stop", "message": {"content": reply}}]})

    output = tmp_path / "focused"
    focus = {role: [selected["title"]] for role in ROLE_NAMES if role != "imaging"}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        summary = run_mdt(FIXTURE, output, provider=Boyue(client), inference=Inference(),
                          role_inference={"imaging": Inference(model="imaging-test")},
                          evidence_by_role=focus, opinion_scope="focused")

    for role in ("neurosurgery", "radiation"):
        assert [row["role"] for row in sent[role]["specialist_opinions"]] == [ROLE_NAMES["imaging"]]
    pharmacy = {row["role"]: row for row in sent["oncology_pharmacy"]["specialist_opinions"]}
    assert set(pharmacy) == {ROLE_NAMES[role] for role in ("primary_oncology", "neurosurgery", "radiation")}
    oncology = pharmacy[ROLE_NAMES["primary_oncology"]]["sections"]
    assert list(oncology) == ["治疗候选路径", "实施条件与协作"]
    assert all(CONDITION in section for section in oncology.values())
    chair = {row["role"]: row for row in sent["chair"]["specialist_opinions"]}
    assert len(chair) == 6 and "来源待核" in chair[ROLE_NAMES["radiation"]]["delivery"]
    assert "治疗史与实际暴露" in chair[ROLE_NAMES["primary_oncology"]]["sections"]
    radiation = json.loads((output / "radiation" / "result.json").read_bytes())
    assert [(cite["source"], cite["status"]) for cite in radiation["citations"]] == [
        (view["patient_sources"][0]["source"], "bound"), (selected["source"], "bound"),
        (f"{on_demand['source']}：未收正文", "unavailable"), (f"{foreign['source']}: 其他上下文", "unavailable")]
    assert f"[{selected['source']}: 所引原句]" in (output / "radiation" / "analysis.md").read_text()
    assert summary["roles"]["neurosurgery"]["source_check_passed"] and not radiation["source_check_passed"]
    assert replay_mdt(FIXTURE, output)["environment_replays"] == 7


def test_unlicensed_preload_does_not_dispatch(tmp_path):
    output = tmp_path / "unlicensed"
    with pytest.raises(ValueError, match="预载证据标题须来自本次许可目录"):
        run_mdt(FIXTURE, output, provider=None, inference=Inference(),
                evidence_by_role={"radiation": ["未授权证据"]})
    assert not output.exists()
    env = Environment(FIXTURE)
    title = env.model_input()["medical_evidence"][0]["title"]
    with pytest.raises(ValueError, match="保留目录读取能力"):
        specialist_view(env, True, evidence_titles=[title])


def test_runtime_failure_can_record_unreadable_artifact(tmp_path):
    (tmp_path / "trace.jsonl").mkdir()
    record = runtime_failure("chair", tmp_path, "synthetic error")
    assert record["artifacts"] == {} and record["unreadable_artifacts"] == ["trace.jsonl"]
    assert record["missing_sections"] == list(SECTIONS["chair"])


def test_unrecognized_reply_is_saved_without_active_image(tmp_path, monkeypatch):
    monkeypatch.setenv("BOYU_API_BASE", BASE_URL)
    monkeypatch.setenv("BOYU_API_KEY", "test-credential")
    raw = "无指定标题\n\n![说明](https://example.invalid/pixel)"

    def handler(request):
        return httpx.Response(200, json={"model": json.loads(request.content)["model"], "choices": [
            {"finish_reason": "stop", "message": {"content": raw}}]})

    output = tmp_path / "consultation"
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = run_specialist(Environment(FIXTURE), output, "radiation", provider=Boyue(client),
                                inference=Inference())
    assert result["sections"] == {} and result["has_reply"]
    rendered = (output / "analysis.md").read_text()
    assert not any(child.type == "image" for token in MARKDOWN.parse(rendered) for child in token.children or [])
    raw_response = json.loads((output / "trace.jsonl").read_text().splitlines()[1])["body"]
    assert json.loads(raw_response)["choices"][0]["message"]["content"] == raw
