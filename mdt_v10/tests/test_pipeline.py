import json

from pydantic import ValidationError
import pytest

from mdt_v10.fakes import FakeEvidenceProvider, FakeLLMProvider
from mdt_v10.models import (
    PreparationDraft,
    ProviderResponse,
    ReportDraft,
    ReviewFinding,
    ReviewerOutput,
    RunConfig,
    TokenUsage,
)
from mdt_v10.pipeline import draft_digest
from mdt_v10.review import ReviewAssessment

from .helpers import SYNTHETIC_CASE, run_case


def test_normal_path_has_three_calls_and_consistent_artifacts(tmp_path):
    result = run_case(tmp_path)

    assert result.exit_code == 0
    assert result.metadata.execution_status == "completed"
    assert result.metadata.review_status == "reviewed_no_material_findings"
    assert result.metadata.decision_report_available is True
    assert result.metadata.clinical_approval is False
    assert len(result.metadata.model_calls) == 3
    assert result.metadata.tool_calls == 1
    assert result.report is not None
    assert len(result.report.sections) == 10
    assert len(result.report.actions) == 1
    assert result.report.clinical_approval is False
    for name in (
        "run.json",
        "facts.json",
        "evidence.json",
        "draft.json",
        "review.json",
        "report.json",
        "report.md",
        "report.html",
    ):
        assert (result.run_dir / name).is_file()
    saved_report = json.loads((result.run_dir / "report.json").read_text())
    saved_review = json.loads((result.run_dir / "review.json").read_text())
    saved_draft = json.loads((result.run_dir / "draft.json").read_text())
    assert saved_report["run_id"] == result.metadata.run_id
    assert saved_review["draft_sha256"] == draft_digest(_clinical_from_saved(saved_draft))


def _clinical_from_saved(value):
    from mdt_v10.models import ClinicalDraft

    return ClinicalDraft.model_validate(value)


def test_prepare_timeout_degrades_but_does_not_invent_preparation(tmp_path):
    llm = FakeLLMProvider()
    llm.queue("prepare", TimeoutError("synthetic provider timeout"))

    result = run_case(tmp_path, llm=llm)

    assert result.exit_code == 2
    assert result.metadata.execution_status == "partial"
    assert result.report is not None
    assert result.report.decision_report_available is True
    assert any("provider timeout" in item for item in result.report.limitations)
    assert len(result.metadata.model_calls) == 3


def test_synthesize_timeout_returns_facts_only_and_exit_two(tmp_path):
    llm = FakeLLMProvider()
    llm.queue("synthesize", TimeoutError("synthetic provider timeout"))

    result = run_case(tmp_path, llm=llm)

    assert result.exit_code == 2
    assert result.metadata.execution_status == "partial"
    assert result.metadata.review_status == "not_generated"
    assert result.metadata.decision_report_available is False
    assert result.report is not None
    assert result.report.generation_mode == "facts_only"
    assert result.report.actions == []
    assert len(result.report.facts) == 3
    assert not (result.run_dir / "draft.json").exists()


def test_malformed_draft_retries_once_then_returns_facts_only(tmp_path):
    llm = FakeLLMProvider()
    llm.queue("synthesize", {"unexpected": "shape"}, {"still": "invalid"})

    result = run_case(tmp_path, llm=llm)

    assert result.exit_code == 2
    assert result.report is not None
    assert result.report.generation_mode == "facts_only"
    assert result.report.actions == []
    synth_calls = [call for call in result.metadata.model_calls if call.stage == "synthesize"]
    assert len(synth_calls) == 2
    assert all(call.status == "failed" for call in synth_calls)
    assert "not_generated" == result.metadata.review_status


def test_review_failure_withholds_decision_report_and_preserves_internal_draft(tmp_path):
    llm = FakeLLMProvider()
    llm.queue("review", TimeoutError("review unavailable"))

    result = run_case(tmp_path, llm=llm)

    assert result.exit_code == 2
    assert result.metadata.execution_status == "partial"
    assert result.metadata.review_status == "review_unavailable"
    assert result.report is not None
    assert result.report.generation_mode == "restricted"
    assert result.report.actions == []
    assert (result.run_dir / "draft.json").is_file()
    saved_draft = json.loads((result.run_dir / "draft.json").read_text())
    assert len(saved_draft["actions"]) == 1
    assert "未经安全核查" in (result.run_dir / "report.md").read_text()


def test_empty_evidence_is_a_gap_not_a_fabricated_source(tmp_path):
    result = run_case(tmp_path, evidence=FakeEvidenceProvider(empty=True))

    assert result.exit_code == 0
    assert result.report is not None
    assert result.report.evidence == []
    assert result.metadata.tool_calls == 1
    assert result.report.gaps
    assert "未读取到可登记原文" in result.report.gaps[0].missing
    assert "E0001" not in (result.run_dir / "report.md").read_text()


class WrongSourceProvider(FakeLLMProvider):
    def complete(self, *, stage, response_model, prompt, timeout_seconds):
        response = super().complete(
            stage=stage,
            response_model=response_model,
            prompt=prompt,
            timeout_seconds=timeout_seconds,
        )
        if stage == "synthesize":
            value = response.value.model_dump(mode="json")
            value["facts"][0]["source_ids"] = ["P9999"]
            return ProviderResponse(value=value, usage=TokenUsage(input_tokens=100, output_tokens=20))
        return response


def test_wrong_source_id_never_reaches_review_or_public_decisions(tmp_path):
    result = run_case(tmp_path, llm=WrongSourceProvider())

    assert result.exit_code == 2
    assert result.metadata.review_status == "not_generated"
    assert result.report is not None
    assert result.report.actions == []
    assert "unknown source IDs" in " ".join(result.metadata.errors)
    assert not (result.run_dir / "review.json").exists()


def test_model_budget_exhaustion_forces_review_unavailable(tmp_path):
    result = run_case(tmp_path, config=RunConfig(max_model_requests=2))

    assert result.exit_code == 2
    assert result.metadata.review_status == "review_unavailable"
    assert result.report is not None
    assert result.report.actions == []
    assert len(result.metadata.model_calls) == 2
    assert "budget exhausted" in " ".join(result.metadata.errors)


def test_unsupported_claim_can_be_withdrawn_in_single_reviewed_revision(tmp_path):
    llm = FakeLLMProvider()
    llm.queue(
        "review",
        ReviewerOutput(
            findings=[
                ReviewFinding(
                    severity="major",
                    category="clinical_safety",
                    target="A0001",
                    description="synthetic material safety finding",
                    supporting_ids=["F0001"],
                    repairable_with_current_sources=False,
                    required_change="withhold the action",
                )
            ]
        ),
    )

    result = run_case(tmp_path, llm=llm)

    assert result.exit_code == 0
    assert result.metadata.review_status == "reviewed_no_material_findings"
    assert result.metadata.revision_attempted is True
    assert len(result.metadata.model_calls) == 5
    assert result.metadata.tool_calls == 1
    assert result.report is not None
    assert result.report.actions == []
    assert "synthetic material safety finding" in (result.run_dir / "review.initial.json").read_text()


def test_single_revision_is_re_reviewed_and_hashes_match(tmp_path):
    llm = FakeLLMProvider()
    llm.queue(
        "review",
        ReviewerOutput(
            findings=[
                ReviewFinding(
                    severity="major",
                    category="evidence",
                    target="A0001",
                    description="synthetic repairable finding",
                    supporting_ids=["F0001"],
                    repairable_with_current_sources=True,
                    required_change="revise the action using current sources",
                )
            ]
        ),
    )

    result = run_case(tmp_path, llm=llm)

    assert result.exit_code == 0
    assert result.metadata.revision_attempted is True
    assert len(result.metadata.model_calls) == 5
    assert (result.run_dir / "draft.initial.json").is_file()
    assert (result.run_dir / "draft.revision.json").is_file()
    review = ReviewAssessment.model_validate_json((result.run_dir / "review.json").read_text())
    selected = json.loads((result.run_dir / "draft.json").read_text())
    initial = json.loads((result.run_dir / "draft.initial.json").read_text())
    assert selected != initial
    assert review.draft_sha256 == draft_digest(_clinical_from_saved(selected))


def test_failed_re_review_rejects_unreviewed_revision(tmp_path):
    llm = FakeLLMProvider()
    llm.queue(
        "review",
        ReviewerOutput(
            findings=[
                ReviewFinding(
                    severity="major",
                    category="evidence",
                    target="A0001",
                    description="synthetic repairable finding",
                    supporting_ids=["F0001"],
                    repairable_with_current_sources=True,
                    required_change="revise",
                )
            ]
        ),
    )
    llm.queue("re_review", TimeoutError("second review failed"))

    result = run_case(tmp_path, llm=llm)

    assert result.exit_code == 2
    assert result.metadata.review_status == "unresolved_material_findings"
    assert result.report is not None
    assert result.report.actions == []
    selected = json.loads((result.run_dir / "draft.json").read_text())
    initial = json.loads((result.run_dir / "draft.initial.json").read_text())
    assert selected == initial


def test_write_failure_is_failed_and_public_reports_are_removed(tmp_path, monkeypatch):
    import mdt_v10.pipeline as pipeline

    real_write = pipeline.atomic_write_text

    def fail_report_markdown(path, content):
        if path.name == "report.md":
            raise OSError("synthetic disk failure")
        real_write(path, content)

    monkeypatch.setattr(pipeline, "atomic_write_text", fail_report_markdown)
    result = run_case(tmp_path)

    assert result.exit_code == 1
    assert result.report is None
    assert result.metadata.execution_status == "failed"
    assert result.metadata.decision_report_available is False
    for name in ("report.json", "report.md", "report.html"):
        assert not (result.run_dir / name).exists()
    saved_run = json.loads((result.run_dir / "run.json").read_text())
    assert saved_run["execution_status"] == "failed"


def test_empty_input_is_failed_without_fake_report(tmp_path):
    result = run_case(tmp_path, text=" \n")

    assert result.exit_code == 1
    assert result.report is None
    assert result.metadata.execution_status == "failed"
    assert result.metadata.model_calls == []
    assert (result.run_dir / "run.json").is_file()
    assert not (result.run_dir / "report.json").exists()


def test_schemas_reject_extra_clinical_fields():
    with pytest.raises(ValidationError):
        PreparationDraft(
            case_summary="x",
            hidden_treatment_instruction="not allowed",
        )
