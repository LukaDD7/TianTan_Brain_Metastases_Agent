"""P/E-only generation and the existing shared structure retry boundary."""
import json

import pytest

from mdt_v10.fakes import FakeLLMProvider
from mdt_v10.models import ProviderResponse, ReportDraft
from .helpers import run_case
from .test_adversarial_regressions import MutatingProvider


def test_generation_schema_uses_only_preexisting_sources_and_renderer_groups_domains(tmp_path):
    schema = ReportDraft.model_json_schema()
    assert "id" not in schema["$defs"]["PatientFactDraft"]["properties"]
    assert "id" not in schema["$defs"]["ActionDraft"]["properties"]
    assert "patient_fact_ids" not in json.dumps(schema)
    assert "action_ids" not in json.dumps(schema)
    assert "fact_ids" not in json.dumps(schema)
    def bind_unextracted_source(value):
        value["actions"][0]["patient_source_ids"] = ["P0002"]
        value["sections"][2]["patient_source_ids"] = ["P0003"]
    result = run_case(tmp_path, llm=MutatingProvider("synthesize", bind_unextracted_source))
    assert result.report.facts[0].id == "F0001"
    assert result.report.actions[0].id == "A0001"
    assert {item.id for item in result.report.patient_sources} == {"P0001", "P0002", "P0003"}
    md = (result.run_dir / "report.md").read_text()
    assert "无效引用" not in md
    assert md.index("## 09") < md.index("#### [A1]") < md.index("## 10")


@pytest.mark.parametrize("broken", ["fact", "action", "section", "evidence"])
def test_unknown_sources_get_one_concrete_retry_before_review(tmp_path, broken):
    class FirstInvalid(FakeLLMProvider):
        def __init__(self):
            super().__init__()
            self.prompts = []
        def complete(self, **kwargs):
            response = super().complete(**kwargs)
            if kwargs["stage"] != "synthesize":
                return response
            self.prompts.append(kwargs["prompt"])
            if len(self.prompts) != 1:
                return response
            value = response.value.model_dump(mode="json")
            if broken == "fact":
                value["facts"][0]["source_ids"] = ["P9999"]
            elif broken == "action":
                value["actions"][0]["patient_source_ids"] = ["P9999"]
            elif broken == "section":
                value["sections"][0]["patient_source_ids"] = ["P9999"]
            else:
                value["actions"][0]["evidence_ids"] = ["E9999"]
            return ProviderResponse(value=value, usage=response.usage)
    provider = FirstInvalid()
    result = run_case(tmp_path, llm=provider)
    assert result.report.decision_report_available
    assert len(provider.prompts) == 2
    assert "9999" in provider.prompts[1]
    assert len(result.metadata.model_calls) == 4
    records = json.loads((result.run_dir / "generation_candidates.internal.json").read_text())
    assert [item["status"] for item in records if item["stage"] == "synthesize"] == ["rejected", "accepted"]


def test_schema_and_source_errors_share_one_retry_and_preserve_rejected_candidates(tmp_path):
    class BothInvalid(FakeLLMProvider):
        def __init__(self):
            super().__init__()
            self.attempts = 0
        def complete(self, **kwargs):
            response = super().complete(**kwargs)
            if kwargs["stage"] == "synthesize":
                self.attempts += 1
                value = response.value.model_dump(mode="json")
                if self.attempts == 1:
                    value.pop("sections")
                else:
                    value["actions"][0]["evidence_ids"] = ["E9999"]
                return ProviderResponse(value=value, usage=response.usage)
            return response
    provider = BothInvalid()
    result = run_case(tmp_path, llm=provider)
    assert provider.attempts == 2
    assert len(result.metadata.model_calls) == 3
    assert result.metadata.review_status == "not_generated"
    assert result.report.actions == []
    assert not (result.run_dir / "draft_review.html").exists()
    records = json.loads((result.run_dir / "generation_candidates.internal.json").read_text())
    rejected = [item for item in records if item["stage"] == "synthesize"]
    assert len(rejected) == 2 and all(item["status"] == "rejected" and item["error"] for item in rejected)


@pytest.mark.parametrize("correct_retry", [True, False])
def test_prepare_catalog_ids_share_structure_retry_and_never_guess_alias(tmp_path, correct_retry):
    from mdt_v10.fakes import FakeEvidenceProvider
    class Catalog(FakeEvidenceProvider):
        def catalog(self, *, timeout_seconds):
            return [{"corpus_id": "synthetic_guideline", "title": "Synthetic source"}]
    class InvalidCorpus(FakeLLMProvider):
        def __init__(self):
            super().__init__()
            self.prompts = []
        def complete(self, **kwargs):
            response = super().complete(**kwargs)
            if kwargs["stage"] != "prepare":
                return response
            self.prompts.append(kwargs["prompt"])
            value = response.value.model_dump(mode="json")
            value["queries"][0]["corpus_ids"] = ["synthetic_guideline" if correct_retry and len(self.prompts) == 2 else "synthetic_guideline_p005"]
            return ProviderResponse(value=value, usage=response.usage)
    provider, evidence = InvalidCorpus(), Catalog()
    result = run_case(tmp_path, llm=provider, evidence=evidence)
    assert len(provider.prompts) == 2
    assert "unknown corpus IDs" in provider.prompts[1]
    prepared = json.loads((result.run_dir / "preparation.json").read_text())
    if correct_retry:
        assert prepared["queries"][0]["corpus_ids"] == ["synthetic_guideline"]
        assert not prepared["degraded"] and evidence.queries
    else:
        assert prepared["degraded"] and prepared["queries"] == []
        assert "synthetic_guideline_p005" in prepared["preparation_error"]
        assert evidence.queries == []
