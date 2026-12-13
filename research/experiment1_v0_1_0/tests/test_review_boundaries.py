from __future__ import annotations

from argparse import Namespace
from pathlib import Path

import pytest

from research.experiment1_v0_1_0 import analysis, pipeline


@pytest.mark.parametrize("identifier", [
    "### 住院号\n123456", "姓名：合成姓名", "病历号: 123456", "MRN: ZX123456",
    "电话：０００００００００００", "**patient name**: Synthetic name",
])
def test_identifier_blocks_both_initial_and_repair_before_adapter(tmp_path, monkeypatch, identifier):
    text = f"{identifier}\n\n合成技术测试。"
    source = pipeline.CaseSource(
        "SYNTHETIC", "synthetic", None, "synthetic.txt", pipeline.sha256_bytes(text.encode()),
        text, pipeline.paragraph_spans(text),
    )
    monkeypatch.setattr(pipeline, "_provider", lambda **kwargs: pytest.fail("called Provider with identifier"))
    with pytest.raises(ValueError, match="direct identifier"):
        pipeline._request_with_repair(source, tmp_path, allow_repair=True)
    with pytest.raises(ValueError, match="direct identifier"):
        pipeline._targeted_repair(source, tmp_path, None, {}, [], [], first_attempt=1, max_requests=1)


def test_field_packet_retains_first_source_field_and_exact_offsets():
    text = ("## Technical metadata\nIgnore this header.\n\n"
            "## Original Clinical Source Fields\r\n### First field\r\nSynthetic line.\r\n\r\n"
            "### Second field\r\n姓名：[已脱敏]")
    paragraphs = pipeline.clinical_paragraphs(text)
    assert len(paragraphs) == 2
    assert paragraphs[0].text == "### First field\r\nSynthetic line."
    assert all(text[paragraph.start:paragraph.end] == paragraph.text for paragraph in paragraphs)
    assert not pipeline.has_direct_identifier(text)


def test_source_scope_and_date_repairs_are_local_and_collect_all_errors():
    text = "Synthetic excerpt."
    source = pipeline.CaseSource(
        "SYNTHETIC", "synthetic", None, "synthetic.txt", "a" * 64, text,
        pipeline.paragraph_spans(text),
    )
    candidate = {"case_id": source.case_id, "assessments": [{
        "date": {"precision": "month", "value": "2025-08-01", "raw": "August 2025"},
        "provenance": [{"source_ids": [{}], "quote": text}],
        "unrelated": "preserve another field",
    }]}
    date_issues = pipeline.validate_date_precision(candidate)
    source_issues, offsets = pipeline.validate_provenance(candidate, source)
    assert not offsets
    paths = pipeline.targeted_issue_paths(date_issues + source_issues)
    assert paths == {"/assessments/0/date", "/assessments/0/provenance/0/source_ids",
                     "/assessments/0/provenance/0/quote"}
    edited = pipeline.apply_local_edits(candidate, [
        {"path": "/assessments/0/date", "operation": "set",
         "value": {"precision": "month", "value": "2025-08", "raw": "August 2025"}},
        {"path": "/assessments/0/provenance/0/source_ids", "operation": "set", "value": ["P0001"]},
    ], paths)
    assert not pipeline.validate_date_precision(edited)
    assert not pipeline.validate_provenance(edited, source)[0]
    assert edited["assessments"][0]["unrelated"] == candidate["assessments"][0]["unrelated"]


def test_partial_record_cannot_override_runtime_identity():
    candidate = {"assessments": [{"case_id": "FORGED", "record_id": "FORGED", "provenance": None}]}
    flat = analysis._record_rows({"PRIVATE": candidate}, {"PRIVATE": {"status": "partial_failed"}})
    assert flat["assessments"][0]["case_id"] == "PRIVATE"
    assert flat["assessments"][0]["record_id"] == "PRIVATE:assessments:0001"
    assert flat["assessments"][0]["source_offsets"] == []


def test_record_proportions_use_the_record_denominator():
    rows = []
    analysis._add_metric(rows, study="S03", metric="test", category="test", numerator=3, denominator=4,
                         unit="record_pair", all_cohort_denominator=1)
    assert rows[0]["rate_assessable"] == 0.75
    assert rows[0]["rate_all_cohort"] is None
    assert rows[0]["all_cohort_N"] == 1


def test_observation_span_uses_distinct_date_slots():
    bounds = [(pipeline.date(2025, 1, 10), pipeline.date(2025, 1, 10)),
              (pipeline.date(2025, 11, 10), pipeline.date(2025, 11, 10)),
              (pipeline.date(2025, 1, 1), pipeline.date(2025, 12, 31))]
    assert analysis._first_last_span([{"range": interval} for interval in bounds]) == (304, 355)


def test_stage_gate_rejects_legacy_boolean(tmp_path: Path):
    source = pipeline.CaseSource("SYNTHETIC", "archive", None, "synthetic.zip", "a" * 64, "", (),
                                 "archived_patient_source")
    pipeline.write_queue_manifest(tmp_path, [source], seed=1, stage="smoke", source_mode="archive")
    pipeline.atomic_write_json(tmp_path / "quality" / "smoke_gate.private.json", {"pass": True})
    with pytest.raises(ValueError, match="current S10 smoke gate"):
        pipeline.require_stage_gate(tmp_path, "smoke", "archive")


def test_full_result_requires_a_completed_artifact_matching_frozen_sources(tmp_path: Path):
    text = "Original synthetic paragraph"
    case_id = "SYNTHETIC"
    digest = pipeline.sha256_bytes(text.encode())
    source = pipeline.CaseSource(case_id, "synthetic", None, "synthetic.txt", digest,
                                 text, pipeline.paragraph_spans(text))
    pipeline.write_queue_manifest(tmp_path, [source], seed=1, stage="pilot")
    case_dir = tmp_path / "cases" / case_id
    pipeline.atomic_write_json(case_dir / "source.private.json", {
        **source.private_manifest_row(), "source_text": text, "source_paragraphs": [
            {"source_id": value.source_id, "text": value.text, "start": value.start, "end": value.end}
            for value in source.paragraphs],
    })
    pipeline.atomic_write_json(case_dir / "case_status.json", {**source.private_manifest_row(), "status": "completed"})
    pipeline.atomic_write_json(case_dir / "candidate.partial.private.json", {
        "schema_version": "0.1.0", "case_id": case_id, **{field: [] for field in pipeline.ARRAY_FIELDS},
    })
    cases, extractions, _ = analysis._case_data(tmp_path, "pilot")
    assert cases[case_id]["status"] == "completed_artifact_failed_validation"
    assert not analysis._completed(extractions, cases)


def test_cohort_analysis_requires_full_queue(tmp_path: Path):
    source = pipeline.CaseSource("SYNTHETIC", "field_packet", None, "synthetic.txt", "a" * 64, "", ())
    pipeline.write_queue_manifest(tmp_path, [source], seed=1, stage="pilot")
    with pytest.raises(ValueError, match="no frozen source queue"):
        analysis._case_data(tmp_path, "cohort")


def test_s10_reviews_deduplicate_and_exclude_conflicting_entries():
    review = {"record_id": "SYNTHETIC", "factual_discrepancy_types": []}
    matching_keys = {("SYNTHETIC",)}
    assert analysis._unique_reviews([review, dict(review)], ("record_id",), matching_keys) == ([review], 0)
    conflict = {**review, "factual_discrepancy_types": ["date"]}
    assert analysis._unique_reviews([review, conflict], ("record_id",), matching_keys) == ([], 1)
    window = {"case_id": "SYNTHETIC", "start": 0, "end": 10, "facts": []}
    assert analysis._unique_reviews([window, dict(window)], ("case_id", "start", "end"),
                                    {("SYNTHETIC", 0, 10)}) == ([window], 0)


def test_archive_analysis_checks_frozen_paragraph_snapshot(tmp_path: Path):
    case_id = "SYNTHETIC"
    text = "Original synthetic paragraph"
    source = pipeline.CaseSource(case_id, "archive", None, "synthetic.zip", "a" * 64, text,
                                 pipeline.paragraph_spans(text), "archived_patient_source")
    pipeline.write_queue_manifest(tmp_path, [source], seed=1, stage="smoke", source_mode="archive")
    case_dir = tmp_path / "cases" / case_id
    pipeline.atomic_write_json(case_dir / "source.private.json", {
        **source.private_manifest_row(), "source_text": "Different synthetic paragraph",
        "source_paragraphs": [
            {"source_id": "P0001", "text": "Different synthetic paragraph",
             "start": 0, "end": len("Different synthetic paragraph")},
        ],
    })
    pipeline.atomic_write_json(case_dir / "case_status.json", {**source.private_manifest_row(), "status": "completed"})
    pipeline.atomic_write_json(case_dir / "clinical_extraction.json", {
        "schema_version": "0.1.0", "case_id": case_id, **{field: [] for field in pipeline.ARRAY_FIELDS},
    })
    cases, extractions, _ = analysis._case_data(tmp_path, "smoke")
    assert cases[case_id]["status"] == "completed_artifact_failed_validation"
    assert not extractions


def test_overlap_cannot_be_inferred_after_last_documented_exposure():
    exact = lambda value: {"value": value, "precision": "day"}
    systemic = {"start": None, "end": exact("2025-01-15")}
    local = {"start": exact("2025-01-16"), "end": None}
    assert analysis._overlap_classification(systemic, local) == "nonoverlap_confirmed"


def test_provider_stage_blocks_marked_source_before_scheduling(tmp_path: Path, monkeypatch):
    text = "住院号: 123456"
    source = pipeline.CaseSource("SYNTHETIC", "synthetic", None, "synthetic.txt", "a" * 64,
                                 text, pipeline.paragraph_spans(text))
    monkeypatch.setattr(pipeline, "load_field_packet_cases", lambda root: [source])
    args = Namespace(model=pipeline.MODEL_ID, root=str(tmp_path), source_mode="field_packets",
                     stage="pilot", count=1, seed=1, run_dir=str(tmp_path / "run"),
                     authorization_basis="synthetic test")
    with pytest.raises(ValueError, match="direct identifier"):
        pipeline.run_stage(args)
    assert not (tmp_path / "run" / "manifest.private.json").exists()
