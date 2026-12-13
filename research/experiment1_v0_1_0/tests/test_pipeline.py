from __future__ import annotations

import json
from types import SimpleNamespace
from pathlib import Path
from zipfile import ZipFile

from jsonschema import Draft202012Validator

from research.experiment1_v0_1_0 import analysis, pipeline


def empty_extraction(case_id: str) -> dict:
    return {
        "schema_version": "0.1.0",
        "case_id": case_id,
        **{field: [] for field in pipeline.ARRAY_FIELDS},
    }


def provenance(source_id: str = "P0001", quote: str = "影像报告") -> dict:
    return {
        "source_ids": [source_id],
        "quote": quote,
        "availability_date": {"value": None, "precision": "unknown", "raw": None},
    }


def assessment(index: int, day: str, compartment: str, direction: str) -> dict:
    return {
        "record_index": index,
        "date": {"value": day, "precision": "day", "raw": day},
        "scope": "compartment",
        "compartment": compartment,
        "direction": direction,
        "response_reported": "not_stated",
        "interpretation_reported": "not_stated",
        "concurrent_regimen_raw": "Drug A",
    }


def systemic_treatment(index: int = 0) -> dict:
    return {
        "record_index": index,
        "category": "systemic",
        "delivery_status": "completed_documented",
        "regimen_raw": "Drug A",
        "start": {"value": "2025-01-01", "precision": "day", "raw": "2025-01-01"},
        "end": {"value": "2025-12-31", "precision": "day", "raw": "2025-12-31"},
    }


def test_original_schema_and_wire_projection_accept_same_valid_nullable_record() -> None:
    source = pipeline.CaseSource(
        case_id="SYNTHETIC_001", dataset="synthetic", patient_id=None,
        source_file="synthetic.txt", source_sha256="0" * 64,
        text="明确年龄未记载。", paragraphs=(pipeline.SourceParagraph("P0001", "明确年龄未记载。", 0, len("明确年龄未记载。")),),
    )
    candidate = empty_extraction(source.case_id)
    candidate["demographics"] = [{
        "age_years": None,
        "age_date": {"value": None, "precision": "unknown", "raw": None},
        "sex": "unknown",
        "provenance": [provenance(quote="明确年龄未记载。")],
    }]
    wire = pipeline.provider_wire_schema()
    wire_errors = list(Draft202012Validator(wire).iter_errors(candidate))
    fixed_errors = list(pipeline.VALIDATOR.iter_errors(candidate))
    source_errors, _ = pipeline.validate_extraction(candidate, source)
    assert wire_errors == []
    assert fixed_errors == []
    assert source_errors == []
    age = wire["properties"]["demographics"]["items"]["properties"]["age_years"]
    assert age["description"] == "病历明确年龄，不由生日推算"


def test_invalid_enum_is_rejected_by_final_fixed_schema() -> None:
    candidate = empty_extraction("SYNTHETIC_002")
    candidate["cancers"] = [{"primary_group": "not_a_fixed_value"}]
    source = pipeline.CaseSource("SYNTHETIC_002", "synthetic", None, "x", "0" * 64,
                                 "", (pipeline.SourceParagraph("P0001", "x", 0, 1),))
    issues, _ = pipeline.validate_extraction(candidate, source)
    assert any(issue["path"].startswith("/cancers/0") for issue in issues)


def test_date_precision_checks_calendar_dates_and_partial_dates() -> None:
    assert pipeline.validate_date_precision({"value": "2024-02-29", "precision": "day", "raw": "29 Feb"}) == []
    assert pipeline.validate_date_precision({"value": "2023-02-29", "precision": "day", "raw": "29 Feb"})
    assert pipeline.validate_date_precision({"value": "2025-13", "precision": "month", "raw": "13th month"})
    assert pipeline.validate_date_precision({"value": None, "precision": "relative", "raw": "三个月后"}) == []
    assert pipeline._date_range({"value": "9999-12", "precision": "month"}) == (
        pipeline.date(9999, 12, 1), pipeline.date(9999, 12, 31))


def test_provenance_requires_exact_quote_and_returns_every_exact_offset() -> None:
    text = "影像报告，影像报告。"
    source = pipeline.CaseSource("SYNTHETIC_003", "synthetic", None, "x", "0" * 64,
                                 text, (pipeline.SourceParagraph("P0001", text, 0, len(text)),))
    candidate = {"assessments": [{"provenance": [provenance(quote="影像报告")]}]}
    issues, offsets = pipeline.validate_provenance(candidate, source)
    assert issues == []
    assert [(row["start"], row["end"]) for row in offsets] == [(0, 4), (5, 9)]
    candidate["assessments"][0]["provenance"][0]["quote"] = "影像 报告"
    issues, _ = pipeline.validate_provenance(candidate, source)
    assert issues[0]["path"].endswith("/quote")


def test_local_repair_removes_array_entries_in_descending_index_order() -> None:
    original = {"items": ["remove-a", "keep", "remove-c"]}
    repaired = pipeline.apply_local_edits(original, [
        {"path": "/items/0", "operation": "remove"},
        {"path": "/items/2", "operation": "remove"},
    ], {"/items/0", "/items/2"})
    assert repaired == {"items": ["keep"]}
    assert original == {"items": ["remove-a", "keep", "remove-c"]}


def test_targeted_repair_sends_repair_schema_and_applies_only_allowed_edit(tmp_path: Path, monkeypatch) -> None:
    source = pipeline.CaseSource(
        "SYNTHETIC_REPAIR", "synthetic", None, "synthetic.txt", "0" * 64,
        "The source says exact phrase.",
        (pipeline.SourceParagraph("P0001", "The source says exact phrase.", 0, len("The source says exact phrase.")),),
    )
    candidate = empty_extraction(source.case_id)
    candidate["conflicts"] = [{
        "topic": "synthetic topic",
        "description": "synthetic description",
        "resolution": "unclear",
        "provenance": [provenance(quote="incorrect quote")],
    }]
    repair_value = {"edits": [{
        "path": "/conflicts/0/provenance/0/quote",
        "operation": "set",
        "value": "exact phrase",
    }]}

    class FakeProvider:
        def __init__(self):
            self.wire_schema = pipeline.provider_wire_schema()
            self.config = SimpleNamespace(max_request_input_tokens=100_000)
            self.responses = []
            self.calls = []
            self.last_body = None

        def estimate_input_tokens(self, *, response_model, prompt):
            return 1

        def complete(self, *, stage, response_model, prompt, timeout_seconds):
            call_index = len(self.calls)
            self.calls.append({"stage": stage, "name": response_model.__name__,
                               "schema": json.loads(json.dumps(self.wire_schema))})
            value = candidate if call_index == 0 else repair_value
            arguments = json.dumps(value)
            self.last_body = {"model": pipeline.MODEL_ID, "tools": [{"function": {
                "name": response_model.__name__, "parameters": self.wire_schema}}]}
            self.responses.append({"response": {"id": f"synthetic-{call_index}", "choices": [{
                "finish_reason": "tool_calls", "message": {"tool_calls": [{"function": {
                    "name": response_model.__name__, "arguments": arguments}}]}}]}})
            return SimpleNamespace(value=arguments,
                                   usage=SimpleNamespace(input_tokens=1, output_tokens=1,
                                                         reasoning_tokens=0, text_tokens=1),
                                   model_name=pipeline.MODEL_ID, finish_reason="tool_calls")

    provider = FakeProvider()
    monkeypatch.setattr(pipeline, "_provider", lambda **kwargs: provider)
    repaired, outcome = pipeline._request_with_repair(source, tmp_path, allow_repair=True)
    assert outcome["status"] == "completed"
    assert repaired["conflicts"][0]["provenance"][0]["quote"] == "exact phrase"
    assert [call["name"] for call in provider.calls] == ["ClinicalExtractionV010", "RepairEdits"]
    repair_schema = provider.calls[1]["schema"]
    assert set(repair_schema["properties"]) == {"edits"}
    assert len(outcome["attempts"]) == 2


def test_quote_repair_can_update_related_source_ids() -> None:
    source = pipeline.CaseSource(
        "SYNTHETIC_SOURCE_ID", "synthetic", None, "synthetic.txt", "2" * 64,
        "first paragraph\n\nsecond paragraph",
        (
            pipeline.SourceParagraph("P0001", "first paragraph", 0, len("first paragraph")),
            pipeline.SourceParagraph("P0002", "second paragraph", 17, 33),
        ),
    )
    candidate = empty_extraction(source.case_id)
    candidate["conflicts"] = [{
        "topic": "synthetic topic",
        "description": "synthetic description",
        "resolution": "unclear",
        "provenance": [{
            **provenance(source_id="P0001", quote="second paragraph"),
        }],
    }]
    issues, _ = pipeline.validate_extraction(candidate, source)

    paths = pipeline.targeted_issue_paths(issues)
    repaired = pipeline.apply_local_edits(candidate, [{
        "path": "/conflicts/0/provenance/0/source_ids",
        "operation": "set",
        "value": ["P0002"],
    }], paths)

    assert "/conflicts/0/provenance/0/quote" in paths
    assert "/conflicts/0/provenance/0/source_ids" in paths
    assert pipeline.validate_extraction(repaired, source)[0] == []


def test_retry_repairs_saved_candidate_without_repeating_initial_extraction(tmp_path: Path, monkeypatch) -> None:
    source_text = "The source says exact phrase."
    source = pipeline.CaseSource(
        "SYNTHETIC_RESUME", "synthetic", None, "synthetic.txt", "1" * 64,
        source_text,
        (pipeline.SourceParagraph("P0001", source_text, 0, len(source_text)),),
    )
    candidate = empty_extraction(source.case_id)
    candidate["conflicts"] = [{
        "topic": "synthetic topic",
        "description": "synthetic description",
        "resolution": "unclear",
        "provenance": [provenance(quote="incorrect quote")],
    }]
    case_dir = tmp_path / "cases" / source.case_id
    candidate_dir = case_dir / "candidate_chunks"
    candidate_dir.mkdir(parents=True)
    chunk_hash = pipeline.sha256_bytes(pipeline.canonical_json(source.provider_input()).encode("utf-8"))
    pipeline.atomic_write_json(candidate_dir / "chunk_001_attempt_001.private.json", {
        "chunk": 1,
        "chunk_sha256": chunk_hash,
        "status": "validation_failed",
        "candidate": candidate,
        "issues": [{"path": "/conflicts/0/provenance/0/quote", "message": "synthetic"}],
    })
    pipeline.atomic_write_json(case_dir / "case_status.json", {
        **source.private_manifest_row(),
        "status": "partial_failed",
        "attempts": [{"attempt": 1, "request_kind": "initial", "status": "completed",
                       "input_tokens": 100, "output_tokens": 100}],
        "started_at_utc": "2026-12-13T00:00:00Z",
    })
    repair_value = {"edits": [{
        "path": "/conflicts/0/provenance/0/quote",
        "operation": "set",
        "value": "exact phrase",
    }]}

    class FakeProvider:
        def __init__(self):
            self.wire_schema = pipeline.provider_wire_schema()
            self.config = SimpleNamespace(max_request_input_tokens=100_000)
            self.responses = []
            self.calls = []
            self.last_body = None

        def estimate_input_tokens(self, *, response_model, prompt):
            return 1

        def complete(self, *, stage, response_model, prompt, timeout_seconds):
            self.calls.append({"stage": stage, "name": response_model.__name__})
            arguments = json.dumps(repair_value)
            self.last_body = {"model": pipeline.MODEL_ID, "tools": [{"function": {
                "name": response_model.__name__, "parameters": self.wire_schema}}]}
            self.responses.append({"response": {"id": "synthetic-repair", "choices": [{
                "finish_reason": "tool_calls", "message": {"tool_calls": [{"function": {
                    "name": response_model.__name__, "arguments": arguments}}]}}]}})
            return SimpleNamespace(value=arguments,
                                   usage=SimpleNamespace(input_tokens=1, output_tokens=1,
                                                         reasoning_tokens=0, text_tokens=1),
                                   model_name=pipeline.MODEL_ID, finish_reason="tool_calls")

    provider = FakeProvider()
    provider_kwargs = []
    def make_provider(**kwargs):
        provider_kwargs.append(kwargs)
        return provider
    monkeypatch.setattr(pipeline, "_provider", make_provider)

    status = pipeline.execute_case(source, tmp_path, max_output_tokens=32_000)

    assert status["status"] == "completed"
    assert [call["name"] for call in provider.calls] == ["RepairEdits"]
    assert provider.calls[0]["stage"] == "experiment1_targeted_local_repair"
    assert {"max_output_tokens": 32_000} in provider_kwargs
    assert [row["request_kind"] for row in status["attempts"]] == ["initial", "targeted_local_repair"]
    saved = json.loads((case_dir / "clinical_extraction.json").read_text(encoding="utf-8"))
    assert saved["conflicts"][0]["provenance"][0]["quote"] == "exact phrase"


def test_utf8_chunking_preserves_all_characters_once() -> None:
    value = "肺部影像 ABC 变化。"
    parts = pipeline._utf8_chunks(value, 7)
    assert "".join(parts) == value
    assert all(len(part.encode("utf-8")) <= 7 or len(part) == 1 for part in parts)


def test_archive_reader_collects_multiple_runs_for_each_patient_source(tmp_path: Path) -> None:
    archive_path = tmp_path / "synthetic_runs.zip"
    input_hash = "a" * 64
    source = [{"id": "P0001", "text": "synthetic source", "start": 0, "end": len("synthetic source")}]
    with ZipFile(archive_path, "w") as archive:
        archive.writestr("case1/sources/patient.json", json.dumps(source))
        archive.writestr("case1/run1/execution.json", json.dumps({"input_sha256": input_hash}))
        archive.writestr("case1/run2/execution.json", json.dumps({"input_sha256": input_hash}))
    cases, counts = pipeline._archive_sources([archive_path])
    assert len(cases) == 1
    assert counts["execution_entries"] == 2
    assert cases[0].patient_id is None
    assert cases[0].paragraphs[0].text == "synthetic source"


def test_assessment_pairing_uses_same_regimen_and_marks_equal_distance_ambiguous() -> None:
    source = pipeline.CaseSource("SYNTHETIC_004", "synthetic", None, "x", "0" * 64,
                                 "", (pipeline.SourceParagraph("P0001", "x", 0, 1),))
    extraction = empty_extraction(source.case_id)
    brain = assessment(0, "2025-05-10", "brain_parenchyma", "increased")
    extracranial = assessment(1, "2025-05-10", "extracranial", "stable")
    pairs, failures = analysis._closest_assessment_pairs([brain], [extracranial], 30,
                                                        extraction, [systemic_treatment()])
    assert failures == []
    assert len(pairs) == 1
    assert analysis._s04_category(pairs[0]) == "CNS_worse_extracranial_stable_or_improved"

    tied_extracranial = [
        assessment(1, "2025-05-08", "extracranial", "stable"),
        assessment(2, "2025-05-12", "extracranial", "stable"),
    ]
    pairs, _ = analysis._closest_assessment_pairs([brain], tied_extracranial, 30,
                                                  extraction, [systemic_treatment()])
    assert len(pairs) == 1
    assert pairs[0]["ambiguous"] is True


def test_assessment_pairing_excludes_low_precision_dates_even_with_explicit_regimen() -> None:
    extraction = empty_extraction("SYNTHETIC_LOW_PRECISION")
    brain = assessment(0, "2025-05-10", "brain_parenchyma", "increased")
    brain["date"] = {"value": "2025-05", "precision": "month", "raw": "May 2025"}
    brain["concurrent_regimen_raw"] = "Drug A"
    extracranial = assessment(1, "2025-05-10", "extracranial", "stable")
    extracranial["concurrent_regimen_raw"] = "Drug A"

    pairs, failures = analysis._closest_assessment_pairs(
        [brain], [extracranial], 30, extraction, [systemic_treatment()])

    assert pairs == []
    assert len(failures) == 1
    assert failures[0]["reason"] == "missing_day_precision"


def test_treatment_overlap_requires_bounded_dates() -> None:
    first = systemic_treatment()
    second = {
        "start": {"value": "2025-06-01", "precision": "day", "raw": "2025-06-01"},
        "end": {"value": "2025-07-01", "precision": "day", "raw": "2025-07-01"},
    }
    assert analysis._overlap_classification(first, second) == "overlap_confirmed"
    assert analysis._overlap_classification(first, {"start": second["start"], "end": None}) == "unknown_open_or_missing_boundary"


def test_month_precision_local_intervention_is_not_negative_in_s04():
    brain = assessment(0, "2025-06-10", "brain_parenchyma", "increased")
    extra = assessment(1, "2025-06-20", "extracranial", "stable")
    system = systemic_treatment()
    pairs, _ = analysis._closest_assessment_pairs([brain], [extra], 30, empty_extraction("SYNTHETIC"), [system])
    month = {"value": "2025-06", "precision": "month"}
    local = {"record_index": 1, "category": "radiotherapy", "target_compartment": "brain_parenchyma",
             "delivery_status": "administered", "start": month, "end": month}
    assert analysis._local_intervention_status(pairs[0], [system, local]) == "timing_unknown"


def test_concurrent_assessment_uses_possible_and_guaranteed_intervals():
    system = systemic_treatment()
    month = {"value": "2025-06", "precision": "month"}
    day = lambda value: {"value": value, "precision": "day"}
    local = {"start": day("2025-06-10"), "end": day("2025-06-15")}
    assert analysis._assessment_overlap(system, local, [analysis._date_range(month)]) == ("unknown", [])
    assert analysis._assessment_overlap(system, local, [None, analysis._date_range(day("2025-06-12"))]) == ("present", [1])
    assert analysis._assessment_overlap(system, local, [analysis._date_range(day("2025-07-01"))]) == ("outside", [])
    assert analysis._assessment_overlap(system, local, [analysis._date_range(day("2025-07-01")), None]) == ("unknown", [])
    surgery = {"start": month, "category": "neurosurgery", "modality": "resection",
               "delivery_status": "administered"}
    assert analysis._overlap_classification(system, surgery) == "overlap_confirmed"
    assert analysis._assessment_overlap(system, surgery, [analysis._date_range(day("2025-06-12"))]) == ("unknown", [])


def test_s05_observation_can_follow_multiple_explicit_same_site_courses():
    case_id = "SYNTHETIC"
    cases = {case_id: {"status": "completed"}}
    observed = {**assessment(0, "2025-06-10", "brain_parenchyma", "increased"),
                "case_id": case_id, "scope": "lesion", "site_raw": "Synthetic lesion",
                "prior_local_treatment_relation": "same_site_explicit", "interpretation_certainty": "unknown"}
    local = {"case_id": case_id, "category": "radiotherapy", "target_compartment": "brain_parenchyma",
             "target_site_raw": "Synthetic lesion", "delivery_status": "administered", "radiation_fractions": 1}
    one = {**local, "start": {"value": "2025-05-01", "precision": "day"}}
    two = {**local, "start": {"value": "2025-05-20", "precision": "day"}}
    rows = []
    analysis._summarize_s05_s06(rows, cases, {case_id: empty_extraction(case_id)},
                               {"assessments": [observed], "treatments": [one, two]})
    timing = next(row for row in rows if row["metric"] == "cases_with_assessable_post_radiotherapy_observation")
    attribution = next(row for row in rows if row["metric"] == "post_radiotherapy_course_attribution")
    assert timing["numerator_n"] == attribution["numerator_n"] == 1


def test_s09_keeps_order_after_baseline_disease_event_separate_from_explicit_link():
    case_id = "SYNTHETIC"
    extraction = empty_extraction(case_id)
    extraction["disease_sites"] = [{"date": {"value": "2025-05-01", "precision": "day"},
                                    "site_raw": "Synthetic lesion"}]
    extraction["followups"] = [{"date": {"value": "2025-06-01", "precision": "day"},
                                "site_raw": "Synthetic lesion", "kind": "repeat_imaging"}]
    rows = []
    analysis._summarize_s09(rows, {case_id: {"status": "completed"}}, {case_id: extraction}, {})
    timing = next(row for row in rows if row["metric"] == "any_ordered_followup")
    linkage = next(row for row in rows if row["metric"] == "any_explicit_prior_event_link")
    assert timing["numerator_n"] == 1
    assert linkage["numerator_n"] == 0
