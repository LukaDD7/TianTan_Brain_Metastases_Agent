"""Contract regressions and isolated transport tests; no live credentials or patients."""
import asyncio
import hashlib
import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from mdt_v10 import http
from mdt_v10.boyue import BoyueProvider
from mdt_v10.cli import build_parser
from mdt_v10.evidence import retrieve_once
from mdt_v10.fakes import FakeLLMProvider
from mdt_v10.llm import BudgetExhausted, RequestBudget, StructuredLLM
from mdt_v10.models import (
    ProviderResponse, ReportDraft, RetrievalQuery, ReviewerOutput, RunConfig,
)
from mdt_v10.retrieval import LiveEvidenceProvider
from .helpers import run_case
from .test_adversarial_regressions import MutatingProvider, material_review, LimitationOnlyRevisionProvider


@pytest.mark.parametrize("stage", ["synthesize", "revise"])
def test_preparation_fact_error_and_omission_can_be_corrected_from_all_original_spans(tmp_path, stage):
    def correct(value):
        value["facts"][0]["statement"] = "2026-01-01: Synthetic MRI report describes one brain lesion."
        value["facts"][0]["source_ids"] = ["P0002"]
        value["facts"].append({
            "statement": "No real patient or clinical recommendation is present.",
            "source_ids": ["P0003"], "status": "observed",
        })
    provider = MutatingProvider(stage, correct)
    if stage == "revise":
        finding = material_review().model_dump(mode="json")
        finding["findings"][0]["target"] = "patient_course"
        provider.queue("review", ReviewerOutput.model_validate(finding))
    result = run_case(tmp_path, llm=provider)
    assert result.exit_code == 0
    assert result.report.facts[0].source_ids == ["P0002"]
    assert result.report.facts[1].source_ids == ["P0003"]


def test_every_model_stage_receives_dates_and_prior_findings_are_sent_to_reviewer(tmp_path):
    class Capture(LimitationOnlyRevisionProvider):
        def __init__(self):
            super().__init__()
            self.payloads = {}
        def complete(self, **kwargs):
            self.payloads[kwargs["stage"]] = json.loads(kwargs["prompt"].rsplit("\n\n输入：\n", 1)[1])
            return super().complete(**kwargs)
    from mdt_v10.pipeline import run_mdt
    from mdt_v10.fakes import FakeEvidenceProvider
    from .helpers import SYNTHETIC_CASE
    provider = Capture()
    provider.queue("review", material_review())
    result = run_mdt(
        SYNTHETIC_CASE, RunConfig(provider="fake"), output_root=tmp_path,
        llm_provider=provider, evidence_provider=FakeEvidenceProvider(),
        clinical_as_of="2026-01-01", knowledge_cutoff="2026-11-01",
    )
    assert result.exit_code == 0
    assert set(provider.payloads) == {"prepare", "synthesize", "review", "revise", "re_review"}
    for payload in provider.payloads.values():
        assert payload["clinical_as_of"] == "2026-01-01"
        assert payload["knowledge_cutoff"] == "2026-11-01"
    assert provider.payloads["re_review"]["prior_material_findings"] == material_review().model_dump()["findings"]
    assert len(result.metadata.model_calls) == 5


def manifest(tmp_path):
    source = tmp_path / "guideline.md"
    source.write_text("\n\n".join(f"# Section {i}\n\nBrain metastases local therapy guidance.\n" for i in range(4)))
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"corpora": [{
        "corpus_id": "synthetic", "text_path": "guideline.md", "title": "Synthetic source",
        "tier": "practice", "published_at": "2020-01-01",
        "text_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
    }]}))
    return path


def test_budget_counts_search_and_each_read_and_preserves_already_read_evidence(tmp_path):
    config = RunConfig(max_tool_calls=2)
    budget = RequestBudget(config)
    provider = LiveEvidenceProvider(manifest(tmp_path))
    query = RetrievalQuery(query="brain metastases local therapy", intent="test", source_types=["guideline"])
    result = retrieve_once([query], provider, config, budget)
    assert result.tool_calls == 2
    assert [call.operation for call in budget.tool_operations] == ["local_guideline_search", "local_guideline_read"]
    assert len(result.evidence) == 1
    assert not result.failures
    assert any(step.phase == "supplement" and step.status == "skipped" and "budget exhausted" in step.reason for step in result.plan)
    assert "#L" in result.evidence[0].locator


def test_external_query_uses_only_controlled_terms_and_failure_preserves_local_evidence(tmp_path, monkeypatch):
    sent = []
    def fail(method, url, **kwargs):
        sent.append(kwargs)
        raise http.HTTPRequestError("synthetic service down")
    monkeypatch.setattr(http, "request", fail)
    provider = LiveEvidenceProvider(manifest(tmp_path), external_tools=["pubmed"])
    query = RetrievalQuery(
        query="brain metastases local therapy PRIVATE_PATIENT_123", intent="test",
        source_types=["guideline", "paper"], external_terms=["brain metastases", "local therapy"],
    )
    config = RunConfig()
    budget = RequestBudget(config)
    result = retrieve_once([query], provider, config, budget)
    assert result.evidence
    assert result.failures[0].kind == "network_error"
    assert "PRIVATE_PATIENT_123" not in json.dumps(sent)
    assert result.tool_calls == len(budget.tool_operations)
    with pytest.raises(ValidationError):
        RetrievalQuery(query="test", intent="test", source_types=["paper"], external_terms=["patient name"])


def test_knowledge_cutoff_excludes_late_or_undated_sources(tmp_path):
    provider = LiveEvidenceProvider(manifest(tmp_path))
    query = RetrievalQuery(query="brain metastases local therapy", intent="test", source_types=["guideline"])
    result = retrieve_once([query], provider, RunConfig(), knowledge_cutoff="2019-01-01")
    assert result.evidence == []
    assert all(item.kind == "time_boundary" for item in result.failures)


@pytest.mark.parametrize(("model_args", "model"), [
    ([], "deepseek-v4-pro"),
    (["--model", "qwen3.8-max"], "qwen3.8-max"),
])
def test_boyue_real_envelope_and_usage_are_preserved_for_malformed_structure_retry(monkeypatch, model_args, model):
    bodies = []
    def respond(method, url, **kwargs):
        bodies.append(kwargs["json"])
        value = '{"invalid":true}' if len(bodies) == 1 else '{"findings":[]}'
        return httpx.Response(200, json={
            "model": kwargs["json"]["model"],
            "usage": {"prompt_tokens": 99, "completion_tokens": 12},
            "choices": [{"message": {"tool_calls": [{"function": {
                "name": "ReviewerOutput", "arguments": value,
            }}]}}],
        })
    monkeypatch.setattr(http, "request", respond)
    args = build_parser().parse_args(["-f", "synthetic.txt", "--out", "out", *model_args])
    config = RunConfig(model_name=args.model, api_base="https://synthetic.example/v1")
    provider = BoyueProvider(config, api_key="synthetic-key")
    llm = StructuredLLM(provider, config)
    assert llm.generate(stage="review", response_model=ReviewerOutput, prompt="中文病例").findings == []
    assert len(bodies) == len(llm.budget.calls) == 2
    assert RunConfig().model_name == "deepseek-v4-pro"
    assert all(body["model"] == model for body in bodies)
    assert all(call.input_tokens == 99 for call in llm.budget.calls)
    assert all(call.model_name == model for call in llm.budget.calls)
    assert "response_format" not in bodies[0]
    assert bodies[0]["tool_choice"]["function"]["name"] == "ReviewerOutput"
    assert provider.estimate_input_tokens(response_model=ReviewerOutput, prompt="中文病例") > len("中文病例".encode())


def test_boyue_preserves_partially_reported_usage(monkeypatch):
    def respond(method, url, **kwargs):
        return httpx.Response(200, json={
            "model": kwargs["json"]["model"],
            "usage": {"prompt_tokens": 123},
            "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{"function": {
                "name": "ReviewerOutput", "arguments": "{\"findings\":[]}",
            }}]}}],
        })

    monkeypatch.setattr(http, "request", respond)
    config = RunConfig(api_base="https://synthetic.example/v1")
    llm = StructuredLLM(BoyueProvider(config, api_key="synthetic-key"), config)

    assert llm.generate(stage="review", response_model=ReviewerOutput, prompt="Synthetic review").findings == []
    assert len(llm.budget.calls) == 1
    assert llm.budget.calls[0].input_tokens == 123
    assert llm.budget.calls[0].output_tokens is None


def test_http_total_deadline_ends_slow_transport_without_retry(monkeypatch):
    calls = []
    async def slow(request):
        calls.append(request)
        await asyncio.sleep(0.2)
        return httpx.Response(200, json={})
    def transport(**kwargs):
        assert kwargs["retries"] == 0
        return httpx.MockTransport(slow)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)
    with pytest.raises(TimeoutError, match="deadline"):
        http.request("POST", "https://synthetic.example", timeout_seconds=0.02)
    assert len(calls) == 1


def test_default_configuration_refuses_fake_provider_without_explicit_test_mode(tmp_path):
    from mdt_v10.pipeline import run_mdt
    from mdt_v10.fakes import FakeEvidenceProvider
    with pytest.raises(ValueError, match="explicit"):
        run_mdt("synthetic", RunConfig(), output_root=tmp_path,
                llm_provider=FakeLLMProvider(), evidence_provider=FakeEvidenceProvider())


def test_missing_findings_does_not_count_as_a_successful_review(tmp_path):
    provider = FakeLLMProvider()
    provider.queue("review", {}, {})
    result = run_case(tmp_path, llm=provider)
    assert result.metadata.review_status == "review_unavailable"
    assert result.report.actions == []
    assert len([call for call in result.metadata.model_calls if call.stage == "review"]) == 2


@pytest.mark.parametrize("invalid_base", [None, "https://["])
def test_missing_boyue_configuration_produces_terminal_facts_only_run_without_requests(tmp_path, monkeypatch, invalid_base):
    from mdt_v10.cli import main
    monkeypatch.delenv("BOYU_API_KEY", raising=False)
    monkeypatch.delenv("BOYU_API_BASE", raising=False)
    case = tmp_path / "case.txt"
    case.write_text("SYNTHETIC source for configuration-failure test\n")
    output = tmp_path / "output"
    args = ["-f", str(case), "--out", str(output)]
    if invalid_base:
        args += ["--api-base", invalid_base]
    assert main(args) == 2
    run_dir = next(output.iterdir())
    run = json.loads((run_dir / "run.json").read_text())
    report = json.loads((run_dir / "report.json").read_text())
    assert run["model_calls"] == []
    assert run["execution_status"] == "partial"
    assert report["generation_mode"] == "facts_only"
    assert report["actions"] == []


def test_boyue_wire_schema_requires_explicit_fields_even_with_python_defaults():
    config = RunConfig(api_base="https://synthetic.example/v1")
    provider = BoyueProvider(config, api_key="synthetic-key")
    schema = provider._body(ReportDraft, "synthetic")["tools"][0]["function"]["parameters"]
    assert set(schema["required"]) == set(schema["properties"])
    assert "actions" in schema["required"] and "facts" in schema["required"]
    for definition in schema.get("$defs", {}).values():
        if "properties" in definition:
            assert set(definition["required"]) == set(definition["properties"])


def test_http_returns_gzip_decoded_content_once(monkeypatch):
    import gzip
    def respond(request):
        return httpx.Response(200, headers={"Content-Encoding": "gzip"},
                              content=gzip.compress(b'{"results":["synthetic"]}'))
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(respond))
    response = http.request("GET", "https://synthetic.example", timeout_seconds=1)
    assert response.json() == {"results": ["synthetic"]}
    assert "content-encoding" not in response.headers


@pytest.mark.parametrize("effort", [None, "low", "high"])
def test_explicit_reasoning_effort_and_token_details_survive_length_retry(monkeypatch, effort):
    bodies = []
    def respond(method, url, **kwargs):
        bodies.append(kwargs["json"])
        return httpx.Response(200, json={
            "model": "deepseek-v4.1-flash",
            "usage": {"prompt_tokens": 99, "completion_tokens": 1024,
                      "completion_tokens_details": {"reasoning_tokens": 1000, "text_tokens": 24}},
            "choices": [{"finish_reason": "length", "message": {"tool_calls": [{"function": {
                "name": "ReviewerOutput", "arguments": '{"findings":[]}',
            }}]}}],
        })
    monkeypatch.setattr(http, "request", respond)
    config = RunConfig(api_base="https://synthetic.example/v1", reasoning_effort=effort)
    llm = StructuredLLM(BoyueProvider(config, api_key="synthetic-key"), config)
    from mdt_v10.llm import LLMCallError
    with pytest.raises(LLMCallError, match="invalid after one retry"):
        llm.generate(stage="review", response_model=ReviewerOutput, prompt="Synthetic review")
    assert len(bodies) == len(llm.budget.calls) == 2
    for body, call in zip(bodies, llm.budget.calls):
        assert ("reasoning_effort" in body) == (effort is not None)
        if effort is not None:
            assert body["reasoning_effort"] == effort
        assert call.output_tokens == 1024
        assert call.reasoning_tokens == 1000
        assert call.text_tokens == 24
        assert call.finish_reason == "length"
        assert call.status == "failed"
