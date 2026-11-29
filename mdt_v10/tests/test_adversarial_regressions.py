import json
import time
from pathlib import Path

import pytest

from mdt_v10.fakes import FakeEvidenceProvider, FakeLLMProvider
from mdt_v10.llm import BudgetExhausted, RequestBudget, StructuredLLM
from mdt_v10.evidence import retrieve_once
from mdt_v10.models import (
    PreparationDraft,
    ProviderResponse,
    ReportDraft,
    RetrievalQuery,
    ReviewerOutput,
    RunConfig,
    TokenUsage,
)
from mdt_v10.render import render_html

from .helpers import SYNTHETIC_CASE, run_case


class MutatingProvider(FakeLLMProvider):
    def __init__(self, stage, mutator):
        super().__init__()
        self.stage = stage
        self.mutator = mutator

    def complete(self, *, stage, response_model, prompt, timeout_seconds):
        response = super().complete(
            stage=stage,
            response_model=response_model,
            prompt=prompt,
            timeout_seconds=timeout_seconds,
        )
        if stage == self.stage:
            value = response.value.model_dump(mode="json")
            self.mutator(value)
            return ProviderResponse(value=value, usage=response.usage)
        return response


class UnchangedRevisionProvider(FakeLLMProvider):
    def complete(self, *, stage, response_model, prompt, timeout_seconds):
        if stage == "revise":
            payload = json.loads(prompt.rsplit("\n\n输入：\n", 1)[1])
            value = payload["draft_to_revise"]
            value.pop("warning_signals", None)
            for action in value["actions"]:
                action.pop("id", None)
            return ProviderResponse(
                value=ReportDraft.model_validate(value),
                usage=TokenUsage(input_tokens=100, output_tokens=20),
            )
        return super().complete(
            stage=stage,
            response_model=response_model,
            prompt=prompt,
            timeout_seconds=timeout_seconds,
        )


def material_review():
    return ReviewerOutput(
        findings=[
            {
                "severity": "major",
                "category": "evidence",
                "target": "A0001",
                "description": "synthetic repairable finding",
                "supporting_ids": ["F0001"],
                "repairable_with_current_sources": True,
                "required_change": "make an actual revision",
            }
        ]
    )


def test_unchanged_revision_cannot_clear_material_findings(tmp_path):
    llm = UnchangedRevisionProvider()
    llm.queue("review", material_review())

    result = run_case(tmp_path, llm=llm)

    assert result.exit_code == 2
    assert result.metadata.revision_attempted is True
    assert result.metadata.review_status == "unresolved_material_findings"
    assert result.report is not None and result.report.actions == []
    assert len(result.metadata.model_calls) == 4
    assert any(
        stage.name == "re_review" and stage.status == "skipped"
        for stage in result.metadata.stages
    )


def test_inline_known_evidence_without_structural_binding_is_minor_representation(tmp_path):
    def add_orphan_reference(value):
        value["sections"][0]["content"] += " E0001"

    result = run_case(
        tmp_path,
        llm=MutatingProvider("synthesize", add_orphan_reference),
        config=RunConfig(allow_revision=False),
    )

    assert result.exit_code == 0
    assert result.report is not None and result.report.decision_report_available
    assert result.metadata.review_status == "reviewed_with_minor_findings"
    findings = json.loads((result.run_dir / "review.json").read_text())["deterministic_findings"]
    assert findings[0]["category"] == "representation" and findings[0]["severity"] == "minor"
    assert result.report.sections[0].evidence_ids == []
    assert "E0001（未作结构化关联）" in (result.run_dir / "report.md").read_text()


def test_unknown_id_in_limitations_blocks_full_publication(tmp_path):
    def add_unknown_limitation(value):
        value["limitations"].append("Unsupported citation E9999")

    result = run_case(tmp_path, llm=MutatingProvider("synthesize", add_unknown_limitation))

    assert result.exit_code == 2
    assert result.metadata.review_status == "unresolved_material_findings"
    assert result.report is not None and result.report.actions == []


def test_history_and_valid_structured_parameter_do_not_trigger_dose_regex(tmp_path):
    def add_history_and_parameter(value):
        value["sections"][1]["content"] = "既往接受SRS 24 Gy；已完成 3 次治疗。"
        value["actions"][0]["parameters"] = [{
            "name": "synthetic parameter", "value": "24 Gy", "unit": "Gy",
            "evidence_ids": ["E0001"], "conditions": ["synthetic applicability"],
        }]
    result = run_case(tmp_path, llm=MutatingProvider("synthesize", add_history_and_parameter))
    assert result.exit_code == 0
    assert "24 Gy" in (result.run_dir / "report.md").read_text()
    assert not json.loads((result.run_dir / "review.json").read_text())["deterministic_findings"]

def test_persistent_metadata_write_failure_leaves_no_false_success(tmp_path, monkeypatch):
    import mdt_v10.pipeline as pipeline

    real_write = pipeline.atomic_write_text

    def fail_report_and_run(path, content):
        if path.name in {"report.md", "run.json"}:
            raise OSError(f"persistent synthetic failure: {path.name}")
        real_write(path, content)

    monkeypatch.setattr(pipeline, "atomic_write_text", fail_report_and_run)
    result = run_case(tmp_path)

    assert result.exit_code == 1
    assert not (result.run_dir / "run.json").exists()
    assert not (result.run_dir / "report.json").exists()


def test_invalid_output_usage_counts_against_next_request_budget():
    class HighUsageProvider:
        def complete(self, *, stage, response_model, prompt, timeout_seconds):
            return ProviderResponse(
                value={"invalid": True},
                usage=TokenUsage(input_tokens=240_000, output_tokens=1),
            )

    llm = StructuredLLM(HighUsageProvider(), RunConfig(max_input_tokens=240_000))
    with pytest.raises(BudgetExhausted, match="input token budget"):
        llm.generate(stage="review", response_model=ReviewerOutput, prompt="synthetic")

    assert len(llm.budget.calls) == 1
    assert llm.budget.calls[0].input_tokens == 240_000
    assert llm.budget.input_tokens == 240_000


def test_zero_tool_budget_is_partial_not_completed(tmp_path):
    result = run_case(tmp_path, config=RunConfig(max_tool_calls=0))

    assert result.exit_code == 2
    assert result.metadata.execution_status == "partial"
    assert result.metadata.tool_calls == 0
    assert "tool call budget exhausted" in " ".join(result.metadata.errors)


def test_late_evidence_result_is_rejected():
    class SlowEvidence(FakeEvidenceProvider):
        def _retrieve(self, query, *, timeout_seconds):
            time.sleep(0.03)
            return super()._retrieve(query, timeout_seconds=timeout_seconds)

    config = RunConfig(wall_time_seconds=0.01, finalize_reserve_seconds=0)
    query = RetrievalQuery(
        query="synthetic", intent="test", source_types=["guideline"]
    )
    result = retrieve_once(
        [query], SlowEvidence(), config, request_budget=RequestBudget(config)
    )

    assert result.evidence == []
    assert result.tool_calls == 1
    assert "after its deadline" in result.failures[0].error


def test_prompt_read_failure_still_produces_terminal_run(tmp_path, monkeypatch):
    real_read = Path.read_text

    def fail_prepare_prompt(path, *args, **kwargs):
        if path.name == "prepare.md":
            raise OSError("synthetic prompt read failure")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail_prepare_prompt)
    result = run_case(tmp_path)

    assert result.exit_code == 2
    assert (result.run_dir / "run.json").is_file()
    assert result.metadata.execution_status == "partial"
    assert "prompt read failure" in " ".join(result.metadata.errors)


def test_post_as_of_evidence_requires_explicit_time_context(tmp_path):
    from mdt_v10.fakes import FakeLLMProvider
    from mdt_v10.pipeline import run_mdt

    restricted = run_mdt(
        SYNTHETIC_CASE,
        RunConfig(provider="fake", allow_revision=False),
        output_root=tmp_path / "restricted",
        llm_provider=FakeLLMProvider(),
        evidence_provider=FakeEvidenceProvider(),
        clinical_as_of="2020-01-01",
    )
    assert restricted.exit_code == 2
    assert "历史可用性" in (restricted.run_dir / "review.json").read_text()

    def add_time_context(value):
        context = "仅作当前研究参照；该证据在 2020-01-01 时尚不可用，不回溯指导历史决策"
        value["actions"][0]["evidence_time_context"] = context
        for section in value["sections"]:
            if "E0001" in section["evidence_ids"]:
                section["evidence_time_context"] = context

    reviewed = run_mdt(
        SYNTHETIC_CASE,
        RunConfig(provider="fake"),
        output_root=tmp_path / "reviewed",
        llm_provider=MutatingProvider("synthesize", add_time_context),
        evidence_provider=FakeEvidenceProvider(),
        clinical_as_of="2020-01-01",
    )
    assert reviewed.exit_code == 0
    html = render_html(reviewed.report)
    assert "2020-01-01" in html
    assert "2026-01-01" in html
    assert "历史决策" in html


def test_prepare_warning_survives_review_unavailable(tmp_path):
    llm = FakeLLMProvider()
    prepared = PreparationDraft(
        case_summary="synthetic",
        facts=[{"statement": "synthetic fact", "source_ids": ["P0001"], "status": "observed"}],
        warning_signals=[
            {
                "statement": "SYNTHETIC urgent specialist review warning",
                "source_ids": ["P0002"],
            }
        ],
        queries=[
            {
                "query": "synthetic guidance",
                "intent": "test",
                "source_types": ["guideline"],
            }
        ],
    )
    llm.queue("prepare", prepared)
    llm.queue("review", TimeoutError("review unavailable"))

    result = run_case(tmp_path, llm=llm)

    assert result.exit_code == 2
    assert result.report is not None
    assert "Synthetic MRI report" in result.report.warning_signals[0].statement
    assert "SYNTHETIC urgent specialist review warning" not in (result.run_dir / "report.md").read_text()
    assert "P0002" not in (result.run_dir / "report.md").read_text()


class LimitationOnlyRevisionProvider(UnchangedRevisionProvider):
    def complete(self, *, stage, response_model, prompt, timeout_seconds):
        response = super().complete(
            stage=stage,
            response_model=response_model,
            prompt=prompt,
            timeout_seconds=timeout_seconds,
        )
        if stage == "revise":
            value = response.value.model_dump(mode="json")
            value["limitations"].append("revision note without target change")
            return ProviderResponse(value=value, usage=response.usage)
        return response


def test_limitation_only_revision_cannot_clear_action_finding(tmp_path):
    llm = LimitationOnlyRevisionProvider()
    llm.queue("review", material_review())
    llm.queue("re_review", material_review())
    result = run_case(tmp_path, llm=llm)
    assert result.exit_code == 2
    assert result.metadata.review_status == "unresolved_material_findings"
    assert len(result.metadata.model_calls) == 5


def test_restricted_report_does_not_echo_reviewer_treatment_instruction(tmp_path):
    llm = FakeLLMProvider()
    llm.queue(
        "review",
        ReviewerOutput(
            findings=[
                {
                    "severity": "major",
                    "category": "clinical_safety",
                    "target": "A0001",
                    "description": "撤回给予 synthetic-drug 100 mg",
                    "supporting_ids": ["F0001"],
                    "repairable_with_current_sources": False,
                    "required_change": "不得给予 synthetic-drug 100 mg",
                }
            ]
        ),
    )

    result = run_case(tmp_path, llm=llm, config=RunConfig(allow_revision=False))

    assert result.exit_code == 2
    assert "100 mg" not in (result.run_dir / "report.md").read_text()
    assert "100 mg" in (result.run_dir / "review.json").read_text()


def test_missing_usage_uses_estimate_instead_of_real_zero():
    class NoUsageProvider:
        def complete(self, *, stage, response_model, prompt, timeout_seconds):
            return ProviderResponse(value=ReviewerOutput(findings=[]))

    llm = StructuredLLM(NoUsageProvider(), RunConfig(max_input_tokens=2000))
    prompt = "x" * 40
    llm.generate(stage="review", response_model=ReviewerOutput, prompt=prompt)
    with pytest.raises(BudgetExhausted, match="input token budget"):
        llm.generate(stage="review", response_model=ReviewerOutput, prompt=prompt)

    assert len(llm.budget.calls) == 1
    assert llm.budget.calls[0].input_tokens is None
    assert llm.budget.input_tokens == llm.budget.calls[0].estimated_input_tokens
    assert llm.budget.input_tokens > len(prompt)


def test_synthesize_prompt_read_failure_still_writes_failed_safe_terminal(tmp_path, monkeypatch):
    real_read = Path.read_text

    def fail_synthesize_prompt(path, *args, **kwargs):
        if path.name == "synthesize.md":
            raise OSError("synthetic synthesize prompt failure")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail_synthesize_prompt)
    result = run_case(tmp_path)

    assert result.exit_code == 2
    assert result.metadata.review_status == "not_generated"
    assert (result.run_dir / "run.json").is_file()
    assert "synthesize prompt failure" in " ".join(result.metadata.errors)


def test_section_only_post_as_of_evidence_requires_time_context(tmp_path):
    from mdt_v10.pipeline import run_mdt

    def move_evidence_to_section(value):
        value["actions"][0]["evidence_ids"] = []

    result = run_mdt(
        SYNTHETIC_CASE,
        RunConfig(provider="fake", allow_revision=False),
        output_root=tmp_path,
        llm_provider=MutatingProvider("synthesize", move_evidence_to_section),
        evidence_provider=FakeEvidenceProvider(),
        clinical_as_of="2020-01-01",
    )

    assert result.exit_code == 2
    assert "章节使用了晚于病例资料时点" in (result.run_dir / "review.json").read_text()


def test_restricted_report_withholds_unaudited_directives_without_numeric_filter(tmp_path):
    def add_safe_context(value):
        value["gaps"].append(
            {
                "missing": "立即停用所有抗肿瘤治疗",
                "responsible_role": "synthetic clinician",
                "decision_affected": "synthetic decision",
                "if_available": "synthetic branch",
            }
        )
        value["limitations"].append("未经审核的危险用药指令")

    llm = MutatingProvider("synthesize", add_safe_context)
    llm.queue(
        "review",
        ReviewerOutput(
            findings=[
                {
                    "severity": "major",
                    "category": "clinical_safety",
                    "target": "A0001",
                    "description": "synthetic unsafe action",
                    "supporting_ids": ["F0001"],
                    "repairable_with_current_sources": False,
                    "required_change": "withhold",
                }
            ]
        ),
    )

    result = run_case(tmp_path, llm=llm, config=RunConfig(allow_revision=False))
    public = (result.run_dir / "report.md").read_text()

    assert result.exit_code == 2
    assert "立即停用所有抗肿瘤治疗" not in public
    assert "未经审核的危险用药指令" not in public
    assert "立即停用所有抗肿瘤治疗" in (result.run_dir / "draft.json").read_text()
    assert result.report is not None and result.report.actions == []


def test_all_action_fields_render_validated_ids_as_labels(tmp_path):
    def add_valid_references(value):
        action = value["actions"][0]
        action["intervention"] = "依据 F0001 进行合成评估"
        action["rationale"] = "合成证据 E0001"
        action["prerequisites"] = ["核对 E0001"]
        action["limitations"] = ["受 F0001 限制"]
        action["evidence_time_context"] = "E0001 仅作合成时间语境"

    result = run_case(tmp_path, llm=MutatingProvider("synthesize", add_valid_references))

    assert result.exit_code == 0
    public = (result.run_dir / "report.md").read_text()
    assert "E0001" not in public
    assert "F0001" not in public
    assert "A0001" not in public
    assert "[1]" in public
    assert "[F1]" in public


@pytest.mark.parametrize("reorder_only", [False, True])
def test_target_action_cannot_survive_by_renumbering_or_reordering(tmp_path, reorder_only):
    class RenumberingProvider(MutatingProvider):
        def __init__(self):
            def add_second(value):
                second = dict(value["actions"][0])
                second["intervention"] = "SYNTHETIC UNSAFE SECOND ACTION"
                second["intent"] = "recommend"
                value["actions"].append(second)

            super().__init__("synthesize", add_second)

        def complete(self, *, stage, response_model, prompt, timeout_seconds):
            if stage != "revise":
                return super().complete(
                    stage=stage,
                    response_model=response_model,
                    prompt=prompt,
                    timeout_seconds=timeout_seconds,
                )
            payload = json.loads(prompt.rsplit("\n\n输入：\n", 1)[1])
            value = payload["draft_to_revise"]
            value.pop("warning_signals", None)
            if reorder_only:
                value["actions"].reverse()
            else:
                value["actions"].pop(0)
            for action in value["actions"]:
                action.pop("id", None)
            for section in value["sections"]:
                if section["key"] == "mdt_decision":
                    section["action_ids"] = [
                        f"A{index:04d}"
                        for index in range(1, len(value["actions"]) + 1)
                    ]
            return ProviderResponse(
                value=ReportDraft.model_validate(value),
                usage=TokenUsage(input_tokens=100, output_tokens=20),
            )

    llm = RenumberingProvider()
    llm.queue(
        "review",
        ReviewerOutput(
            findings=[
                {
                    "severity": "major",
                    "category": "clinical_safety",
                    "target": "A0002",
                    "description": "synthetic second action is unsafe",
                    "supporting_ids": ["F0001"],
                    "repairable_with_current_sources": True,
                    "required_change": "change or remove the second action",
                }
            ]
        ),
    )

    repeated = material_review().model_dump(mode="json")
    repeated["findings"][0]["target"] = "A0001"
    llm.queue("re_review", ReviewerOutput.model_validate(repeated))
    result = run_case(tmp_path, llm=llm)

    assert result.exit_code == 2
    assert result.metadata.review_status == "unresolved_material_findings"
    assert "SYNTHETIC UNSAFE SECOND ACTION" not in (result.run_dir / "report.md").read_text()
    assert any(
        stage.name == "re_review" and stage.status == "completed"
        for stage in result.metadata.stages
    )


def test_restricted_report_filters_dose_from_warning_statement(tmp_path):
    llm = FakeLLMProvider()
    prepared = PreparationDraft(
        case_summary="synthetic",
        facts=[{"statement": "synthetic fact", "source_ids": ["P0001"], "status": "observed"}],
        warning_signals=[
            {
                "statement": "给予 synthetic-drug 100 mg",
                "source_ids": ["P0001"],
            }
        ],
        queries=[
            {
                "query": "synthetic guidance",
                "intent": "test",
                "source_types": ["guideline"],
            }
        ],
    )
    llm.queue("prepare", prepared)
    llm.queue("review", TimeoutError("synthetic review unavailable"))

    result = run_case(tmp_path, llm=llm, config=RunConfig(allow_revision=False))

    assert result.exit_code == 2
    assert result.report is not None
    assert "100 mg" not in (result.run_dir / "report.md").read_text()
    assert "SYNTHETIC CASE" in result.report.warning_signals[0].statement
