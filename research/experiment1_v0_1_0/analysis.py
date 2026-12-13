"""Private record tables and protocol-fixed descriptive summaries for Experiment 1."""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import statistics
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Any

from . import pipeline


DATE_FIELDS = {
    "cancers": ("date",),
    "biomarkers": ("date",),
    "disease_sites": ("date",),
    "treatments": ("start", "end"),
    "assessments": ("date",),
    "clinical_statuses": ("date",),
    "documented_decisions": ("date",),
    "followups": ("date",),
}
ACTUAL_TREATMENT_STATUSES = {
    "administered", "ongoing_documented", "completed_documented", "stopped_documented",
}
LOCAL_TREATMENT_CATEGORIES = {"radiotherapy", "neurosurgery", "other_local"}
COHORT_ARRAY_FIELDS = pipeline.ARRAY_FIELDS


def _read_json(path: Path, fallback: Any = None) -> Any:
    if not path.is_file():
        return fallback
    return json.loads(path.read_text(encoding="utf-8"))


def _write_csv(path: Path, rows: list[dict[str, Any]], headers: list[str] | None = None) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    if headers is None:
        headers = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
                             for key, value in row.items()})
    path.chmod(0o600)


def _stage_queue_paths(run_dir: Path, scope: str) -> list[Path]:
    if scope == "smoke":
        manifest = _read_json(run_dir / "manifest.private.json", {})
        modes = [entry["source_mode"] for entry in manifest.get("stages", []) if entry["stage"] == "smoke"]
        paths = [pipeline.latest_stage_queue(run_dir, "smoke", modes[-1])] if modes else []
    elif scope == "pilot":
        paths = [pipeline.latest_stage_queue(run_dir, "pilot", "field_packets")]
    else:
        paths = [pipeline.latest_stage_queue(run_dir, "full", "field_packets")]
    return [path for path in paths if path is not None]


def _case_data(run_dir: Path, scope: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    paths = _stage_queue_paths(run_dir, scope)
    if not paths:
        raise ValueError("no frozen source queue for the selected analysis scope")
    queue, sources = pipeline.stage_sources(paths[0])
    cases: dict[str, dict[str, Any]] = {}
    extractions: dict[str, dict[str, Any]] = {}
    for case_id, source_meta in sources.items():
        case_dir = run_dir / "cases" / case_id
        status = _read_json(case_dir / "case_status.json", {})
        source = _read_json(case_dir / "source.private.json", {})
        case = {
            **source_meta,
            **{key: status.get(key) for key in (
                "chunk_outcomes", "validation_issue_count", "validation_issues",
                "provider_usage_unknown", "started_at_utc", "completed_at_utc", "source_chunk_count",
                "exact_duplicates_removed",
            )},
            "attempts": pipeline.recorded_attempts(case_dir, status),
            "source_text": source.get("source_text"),
            "source_paragraphs": source.get("source_paragraphs") or [],
            "status": status.get("status", "not_run"),
            "extraction_kind": "none",
        }
        case["source_mapping_key"] = case.get("source_mapping_key", case.get("patient_id"))
        case["patient_id"] = None
        cases[case_id] = case
        if status and (status.get("case_id") != case_id or source.get("case_id") != case_id
                       or status.get("input_sha256") != source_meta["input_sha256"]
                       or source.get("input_sha256") != source_meta["input_sha256"]
                       or (case.get("source_kind") == "field_packet"
                           and pipeline.sha256_bytes((case["source_text"] or "").encode("utf-8"))
                           != source_meta["input_sha256"])):
            case["status"] = "source_identity_mismatch"
            continue
        if case["status"] == "completed":
            extraction = _read_json(case_dir / "clinical_extraction.json")
            bound_source = _make_source(case)
            windows = bound_source.paragraphs
            source_matches = windows and len(windows) == source.get("paragraph_count")
            if queue.get("dispatch_policy"):
                source_matches = source_matches and (
                    source_meta.get("source_snapshot_sha256") == pipeline.source_snapshot_sha256(windows)
                )
            if case.get("source_kind") == "field_packet":
                expected = (pipeline.clinical_paragraphs(bound_source.text) if queue.get("dispatch_policy")
                            else pipeline.paragraph_spans(bound_source.text))
                source_matches = source_matches and windows == expected
            issues, _ = pipeline.validate_extraction(extraction, bound_source)
            if source_matches and not issues:
                extractions[case_id] = extraction
                case["extraction_kind"] = "completed"
                continue
            case["status"] = "completed_artifact_failed_validation"
            case["validation_issues"] = issues or [{"path": "/", "message": "source paragraph snapshot mismatch"}]
        partial = _read_json(case_dir / "candidate.partial.private.json")
        if isinstance(partial, dict):
            case["extraction_kind"] = "partial"
            extractions[case_id] = partial
    return cases, extractions, {"queue": queue, "queue_path": paths[0]}


def _record_rows(extractions: dict[str, dict[str, Any]], cases: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    flattened: dict[str, list[dict[str, Any]]] = {field: [] for field in COHORT_ARRAY_FIELDS}
    for case_id in sorted(extractions):
        extraction = extractions[case_id]
        case = cases[case_id]
        source = _make_source(case) if case.get("source_paragraphs") else None
        offsets_by_record: dict[tuple[str, int, int], list[dict[str, Any]]] = defaultdict(list)
        if source is not None:
            _, offsets = pipeline.validate_provenance(extraction, source)
            for offset in offsets:
                offsets_by_record[(offset["record_field"], offset["record_index"],
                                   offset["provenance_index"])].append({
                    "source_id": offset["source_id"], "start": offset["start"], "end": offset["end"]})
        for field in COHORT_ARRAY_FIELDS:
            items = extraction.get(field, [])
            if not isinstance(items, list):
                continue
            for index, item in enumerate(items):
                if not isinstance(item, dict):
                    continue
                row = {
                    **item,
                    "case_id": case_id,
                    "record_id": f"{case_id}:{field}:{index + 1:04d}",
                    "input_sha256": case.get("input_sha256"),
                    "extraction_status": case.get("status"),
                    "record_index": index,
                }
                provenance = item.get("provenance")
                row["source_offsets"] = [offset for provenance_index in range(len(provenance))
                                          for offset in offsets_by_record.get((field, index, provenance_index), [])
                                          ] if isinstance(provenance, list) else []
                flattened[field].append(row)
    return flattened


def _date_range(value: Any) -> tuple[date, date] | None:
    try:
        return pipeline._date_range(value) if isinstance(value, dict) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _day(value: Any) -> date | None:
    if not isinstance(value, dict) or value.get("precision") != "day":
        return None
    interval = _date_range(value)
    return interval[0] if interval and interval[0] == interval[1] else None


def _date_is_known(value: Any) -> bool:
    return _date_range(value) is not None


def _prov_available(record: dict[str, Any]) -> bool:
    for provenance in record.get("provenance", []) if isinstance(record.get("provenance"), list) else []:
        if _date_is_known(provenance.get("availability_date")):
            return True
    return False


def _normal(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def _actual(treatment: dict[str, Any]) -> bool:
    return treatment.get("delivery_status") in ACTUAL_TREATMENT_STATUSES


def _system(treatment: dict[str, Any]) -> bool:
    return _actual(treatment) and treatment.get("category") == "systemic"


def _local_cns(treatment: dict[str, Any]) -> bool:
    return (_actual(treatment) and treatment.get("category") in LOCAL_TREATMENT_CATEGORIES
            and treatment.get("target_compartment") in {
                "brain_parenchyma", "leptomeningeal", "spinal_non_LM", "CNS_unspecified"})


def _event_date_slots(extraction: dict[str, Any]):
    for field, names in DATE_FIELDS.items():
        for index, record in enumerate(extraction.get(field, [])):
            if field == "treatments" and not _actual(record):
                continue
            for name in names:
                yield field, index, name, record.get(name)


def _event_dates(extraction: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"field": field, "record_index": index, "date_field": name, "range": interval}
            for field, index, name, value in _event_date_slots(extraction)
            if (interval := _date_range(value)) is not None]


def _first_last_span(dates: list[dict[str, Any]]) -> tuple[int | None, int | None]:
    if len(dates) < 2:
        return None, None
    intervals = [row["range"] for row in dates]
    lower = max(start for start, _ in intervals) - min(end for _, end in intervals)
    earliest = sorted(range(len(intervals)), key=lambda idx: intervals[idx][0])[:2]
    latest = sorted(range(len(intervals)), key=lambda idx: intervals[idx][1])[-2:]
    upper = max(intervals[end][1] - intervals[start][0] for start in earliest for end in latest
                if start != end)
    return max(0, lower.days), max(0, upper.days)


def _add_metric(rows: list[dict[str, Any]], *, study: str, metric: str, category: str,
                numerator: int | float | None, denominator: int | float,
                unknown: int | None = None, not_applicable: int | None = None,
                unit: str = "case", denominator_definition: str = "all cohort cases",
                all_cohort_denominator: int | None = None, ci: tuple[float, float] | None = None,
                notes: str = "") -> None:
    count_unit = unit in {"case", "record", "record_pair", "attempt", "provenance"}
    rate = numerator / denominator if count_unit and numerator is not None and denominator else None
    case_rate = (numerator / all_cohort_denominator
                 if unit == "case" and numerator is not None and all_cohort_denominator else None)
    rows.append({
        "study_id": study,
        "metric": metric,
        "category": category,
        "numerator_n": numerator,
        "denominator_N": denominator,
        "unknown_n": unknown,
        "not_applicable_n": not_applicable,
        "unit": unit,
        "denominator_definition": denominator_definition,
        "all_cohort_N": all_cohort_denominator,
        "rate_assessable": rate,
        "rate_all_cohort": case_rate,
        "bootstrap_95ci_low": ci[0] if ci else None,
        "bootstrap_95ci_high": ci[1] if ci else None,
        "notes": notes,
    })


def _case_count(records_by_case: dict[str, list[dict[str, Any]]], predicate) -> int:
    return sum(any(predicate(record) for record in rows) for rows in records_by_case.values())


def _bootstrap_interval(values: list[int], seed: int, replicates: int = 2000) -> tuple[float, float] | None:
    if len(values) < 2:
        return None
    rng = random.Random(seed)
    size = len(values)
    rates = []
    for _ in range(replicates):
        sample = [values[rng.randrange(size)] for _ in range(size)]
        rates.append(sum(sample) / size)
    rates.sort()
    return rates[int(0.025 * (replicates - 1))], rates[int(0.975 * (replicates - 1))]


def _write_flat_tables(run_dir: Path, scope: str, cases: dict[str, dict[str, Any]],
                       extractions: dict[str, dict[str, Any]], flat: dict[str, list[dict[str, Any]]]) -> None:
    tables_dir = run_dir / "analysis_private" / scope / "tables"
    case_rows = []
    for case_id, case in cases.items():
        row = {key: value for key, value in case.items() if key not in {"source_text", "source_paragraphs"}}
        if case["status"] == "completed" and case_id in extractions:
            extraction = extractions[case_id]
            dated = _event_dates(extraction)
            lower, upper = _first_last_span(dated)
            row.update({
                "sortable_event_count": len({(event["field"], event["record_index"]) for event in dated}),
                "observation_span_min_days": lower, "observation_span_max_days": upper,
                "assessment_count": len(extraction["assessments"]),
                "actual_intervention_count": sum(_actual(treatment) for treatment in extraction["treatments"]),
                "empty_extraction_fields": [field for field in COHORT_ARRAY_FIELDS if not extraction[field]],
            })
        case_rows.append(row)
    _write_csv(tables_dir / "case_manifest.csv", case_rows)
    for field, rows in flat.items():
        definition = pipeline.SCHEMA["properties"][field]["items"]["$ref"].rsplit("/", 1)[1]
        headers = ["case_id", "record_id", "input_sha256", "extraction_status", "record_index",
                   *pipeline.SCHEMA["$defs"][definition]["properties"], "source_offsets"]
        _write_csv(tables_dir / f"{field}.csv", rows, headers=headers)


def _by_case(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        result[row["case_id"]].append(row)
    return dict(result)


def _completed(extractions: dict[str, dict[str, Any]], cases: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {case_id: extraction for case_id, extraction in extractions.items()
            if cases.get(case_id, {}).get("status") == "completed"}


def _summarize_s01_s03(rows: list[dict[str, Any]], cases: dict[str, dict[str, Any]],
                       extractions: dict[str, dict[str, Any]], flat: dict[str, list[dict[str, Any]]]) -> None:
    cohort_n = len(cases)
    complete = _completed(extractions, cases)
    completed_ids = set(complete)
    safe_statuses = {
        "completed", "partial_failed", "failed", "not_run", "in_progress", "failed_before_or_during_request",
        "source_identity_mismatch", "completed_artifact_failed_validation",
    }
    status_counts = Counter(case["status"] if case["status"] in safe_statuses else "other_extraction_status"
                            for case in cases.values())
    extraction_unknown = cohort_n - len(complete)
    for status, count in sorted(status_counts.items()):
        _add_metric(rows, study="S01", metric="extraction_status", category=status,
                    numerator=count, denominator=cohort_n,
                    denominator_definition="all selected source cases", all_cohort_denominator=cohort_n)
    mapped_keys = {case.get("source_mapping_key") for case in cases.values() if case.get("source_mapping_key")}
    _add_metric(rows, study="S01", metric="mapped_patient_keys", category="distinct_supplied_keys",
                numerator=len(mapped_keys), denominator=cohort_n, unit="patient_key",
                denominator_definition="selected source cases",
                all_cohort_denominator=cohort_n,
                notes="Manifest keys are counted as supplied.")
    _add_metric(rows, study="S01", metric="cases_with_mapping_key", category="present_in_source_manifest",
                numerator=sum(bool(case.get("source_mapping_key")) for case in cases.values()), denominator=cohort_n,
                all_cohort_denominator=cohort_n)
    _add_metric(rows, study="S01", metric="independent_patient_count", category="not_independently_verified",
                numerator=None, denominator=cohort_n, unknown=cohort_n, unit="patient_key",
                denominator_definition="all selected source cases", all_cohort_denominator=cohort_n)

    cancer_by_case = _by_case([row for row in flat["cancers"] if row["case_id"] in completed_ids])
    site_by_case = _by_case([row for row in flat["disease_sites"] if row["case_id"] in completed_ids])
    for metric, groups, category_fields in (
        ("cancer", cancer_by_case, ("primary_group", "diagnosis_status")),
        ("disease_site", site_by_case, ("compartment", "status")),
    ):
        counts: Counter[str] = Counter()
        case_counts: Counter[str] = Counter()
        known_cases = set()
        for case_id, records in groups.items():
            categories = ["|".join(row[field] for field in category_fields) for row in records]
            counts.update(categories)
            case_counts.update(set(categories))
            if any(all(row[field] != "unknown" for field in category_fields) for row in records):
                known_cases.add(case_id)
        for category, count in sorted(counts.items()):
            _add_metric(rows, study="S01", metric=f"{metric}_record_distribution", category=category,
                        numerator=count, denominator=counts.total(), unit="record",
                        denominator_definition="records in completed extraction cases",
                        all_cohort_denominator=cohort_n)
            if "unknown" not in category.split("|"):
                _add_metric(rows, study="S01", metric=f"cases_with_{metric}_record", category=category,
                            numerator=case_counts[category], denominator=len(known_cases),
                            unknown=cohort_n - len(known_cases),
                            denominator_definition="cases with at least one documented category and status",
                            all_cohort_denominator=cohort_n)
        _add_metric(rows, study="S01", metric="case_field_coverage", category=metric,
                    numerator=len(known_cases), denominator=cohort_n, unknown=cohort_n - len(known_cases),
                    all_cohort_denominator=cohort_n)

    for metric, ids in (
        ("histology_recorded", {case_id for case_id, records in cancer_by_case.items()
                                if any(_meaningful(row.get("histology_raw")) for row in records)}),
        ("biomarker_recorded", {row["case_id"] for row in flat["biomarkers"] if row["case_id"] in completed_ids}),
        ("age_recorded", {row["case_id"] for row in flat["demographics"] if row["case_id"] in completed_ids
                          and row["age_years"] is not None}),
        ("sex_recorded", {row["case_id"] for row in flat["demographics"] if row["case_id"] in completed_ids
                          and row["sex"] != "unknown"}),
    ):
        _add_metric(rows, study="S01", metric="case_field_coverage", category=metric,
                    numerator=len(ids), denominator=cohort_n, unknown=cohort_n - len(ids),
                    all_cohort_denominator=cohort_n)
    biomarker_records = sum(len(complete[case_id]["biomarkers"]) for case_id in complete)
    _add_metric(rows, study="S01", metric="molecular_testing_records", category="documented",
                numerator=biomarker_records, denominator=len(complete), unit="record_count",
                unknown=extraction_unknown, denominator_definition="completed extraction cases",
                all_cohort_denominator=cohort_n)
    # Free-text histology, marker names and private excerpts stay in the flat record tables.
    sex_cases: dict[str, set[str]] = defaultdict(set)
    for row in flat["demographics"]:
        if row["case_id"] in completed_ids and row["sex"] != "unknown":
            sex_cases[row["sex"]].add(row["case_id"])
    sex_known = set().union(*sex_cases.values())
    for sex, ids in sorted(sex_cases.items()):
        _add_metric(rows, study="S01", metric="documented_sex", category=sex,
                    numerator=len(ids), denominator=len(sex_known), unknown=cohort_n - len(sex_known),
                    denominator_definition="cases with documented sex", all_cohort_denominator=cohort_n)
    multiple = {
        case_id for case_id, records in cancer_by_case.items()
        if len({row["primary_group"] for row in records
                if row["diagnosis_status"] == "confirmed_documented" and row["primary_group"] != "unknown"}) > 1
    }
    conflict = {row["case_id"] for row in flat["conflicts"] if row["case_id"] in completed_ids}
    for category, ids in (("multiple_confirmed_primary_groups", multiple), ("documented_conflict", conflict)):
        _add_metric(rows, study="S01", metric="case_coverage_special_records", category=category,
                    numerator=len(ids), denominator=len(complete), unknown=extraction_unknown,
                    denominator_definition="cases with completed extraction",
                    all_cohort_denominator=cohort_n)

    event_counts = Counter()
    precision_counts = Counter()
    availability_cases = set()
    availability_rows = 0
    availability_all = 0
    assessments_by_case = _by_case([row for row in flat["assessments"] if row["case_id"] in completed_ids])
    actual_treatments_by_case = _by_case([row for row in flat["treatments"]
                                         if row["case_id"] in completed_ids and _actual(row)])
    longitudinal_cases = 0
    assessable_longitudinal = 0
    span_lowers = []
    span_uppers = []
    for extraction in complete.values():
        dated = _event_dates(extraction)
        event_counts[len({(event["field"], event["record_index"]) for event in dated})] += 1
        precision_counts.update(value.get("precision", "unknown")
                                for _, _, _, value in _event_date_slots(extraction))
        availability_flags = [_prov_available(record)
                              for field in COHORT_ARRAY_FIELDS for record in extraction[field]]
        availability_all += len(availability_flags)
        availability_rows += sum(availability_flags)
        if any(availability_flags):
            availability_cases.add(extraction["case_id"])
        bounds = [_date_range(row.get("date")) for row in extraction["assessments"]]
        bounds = [item for item in bounds if item is not None]
        if len(bounds) >= 2:
            assessable_longitudinal += 1
            longitudinal_cases += max(first for first, _ in bounds) > min(last for _, last in bounds)
        lower, upper = _first_last_span(dated)
        if lower is not None and upper is not None:
            span_lowers.append(lower)
            span_uppers.append(upper)
    _add_metric(rows, study="S02", metric="cases_with_sortable_event_date", category="any_known_calendar_date",
                numerator=len(complete) - event_counts[0], denominator=cohort_n,
                unknown=extraction_unknown + event_counts[0], all_cohort_denominator=cohort_n)
    for count, occurrences in sorted(event_counts.items()):
        _add_metric(rows, study="S02", metric="sortable_events_per_case", category=str(count),
                    numerator=occurrences, denominator=len(complete), unknown=extraction_unknown,
                    denominator_definition="completed extraction cases", all_cohort_denominator=cohort_n)
    unknown_dates = precision_counts["relative"] + precision_counts["unknown"]
    for precision in ("day", "month", "year", "relative", "unknown"):
        _add_metric(rows, study="S02", metric="event_date_precision", category=precision,
                    numerator=precision_counts[precision], denominator=precision_counts.total(),
                    unknown=unknown_dates, unit="record", denominator_definition="event date fields in completed cases",
                    all_cohort_denominator=cohort_n)
    _add_metric(rows, study="S02", metric="document_availability_date", category="calendar_date_extracted",
                numerator=availability_rows, denominator=availability_all,
                unknown=availability_all - availability_rows,
                unit="record", denominator_definition="extracted records in completed cases",
                all_cohort_denominator=cohort_n)
    _add_metric(rows, study="S02", metric="cases_with_document_availability_date", category="calendar_date_extracted",
                numerator=len(availability_cases), denominator=cohort_n, unknown=cohort_n - len(availability_cases),
                all_cohort_denominator=cohort_n)
    _add_metric(rows, study="S02", metric="longitudinal_assessment_proxy", category="two_provably_distinct_dates",
                numerator=longitudinal_cases, denominator=assessable_longitudinal,
                unknown=cohort_n - assessable_longitudinal,
                denominator_definition="completed cases with at least two calendar-dated assessments",
                all_cohort_denominator=cohort_n)
    for measure, values in (("lower", span_lowers), ("upper", span_uppers)):
        _add_metric(rows, study="S02", metric=f"first_last_observation_span_days_{measure}",
                    category="median", numerator=statistics.median(values) if values else None,
                    denominator=len(values), unknown=cohort_n - len(values), unit="days",
                    denominator_definition="completed cases with at least two calendar-dated event slots",
                    all_cohort_denominator=cohort_n)
    for metric, groups in (("assessment", assessments_by_case), ("actual_intervention", actual_treatments_by_case)):
        by_count = Counter(len(groups.get(case_id, [])) for case_id in completed_ids)
        for count, occurrences in sorted(by_count.items()):
            _add_metric(rows, study="S02", metric=f"{metric}_count_per_case", category=str(count),
                        numerator=occurrences, denominator=len(complete), unknown=extraction_unknown,
                        denominator_definition="completed extraction cases", all_cohort_denominator=cohort_n)

    treatment_rows = [row for row in flat["treatments"] if row["case_id"] in completed_ids]
    treatment_groups = _by_case(treatment_rows)
    actual_rows = [row for row in treatment_rows if _actual(row)]
    actual_by_status = Counter(row.get("delivery_status", "unknown") for row in treatment_rows)
    actual_domain = Counter((row.get("category", "unknown"), row.get("modality", "unknown"),
                             row.get("phase", "not_stated")) for row in actual_rows)
    for status, count in sorted(actual_by_status.items()):
        _add_metric(rows, study="S03", metric="treatment_delivery_status", category=status,
                    numerator=count, denominator=len(treatment_rows), unit="record",
                    denominator_definition="extracted treatment records in completed cases",
                    all_cohort_denominator=cohort_n)
    for (category, modality, phase), count in sorted(actual_domain.items()):
        _add_metric(rows, study="S03", metric="actual_treatment_pathway", category=f"{category}|{modality}|{phase}",
                    numerator=count, denominator=len(actual_rows), unit="record",
                    denominator_definition="actual-status treatment records in completed cases",
                    all_cohort_denominator=cohort_n)
    for path_type, predicate in (
        ("systemic", _system), ("systemic_combination", lambda row: _system(row) and row["modality"] == "combination"),
        ("local_radiotherapy", lambda row: _actual(row) and row["category"] == "radiotherapy"),
        ("neurosurgery", lambda row: _actual(row) and row["category"] == "neurosurgery"),
        ("intrathecal", lambda row: _actual(row) and row["category"] == "intrathecal"),
    ):
        _add_metric(rows, study="S03", metric="cases_with_documented_actual_pathway", category=path_type,
                    numerator=_case_count(treatment_groups, predicate), denominator=len(treatment_groups),
                    unknown=cohort_n - len(treatment_groups),
                    denominator_definition="cases with at least one treatment record",
                    all_cohort_denominator=cohort_n)
    temporal_counts = Counter()
    temporal_case_sets: dict[str, set[str]] = defaultdict(set)
    for case_id, records in treatment_groups.items():
        actual_case = [record for record in records if _actual(record)]
        for first_index, first in enumerate(actual_case):
            for second in actual_case[first_index + 1:]:
                relation = _overlap_classification(first, second)
                temporal_counts[relation] += 1
                temporal_case_sets[relation].add(case_id)
    timing_assessable = temporal_counts["overlap_confirmed"] + temporal_counts["nonoverlap_confirmed"]
    for relation, count in sorted(temporal_counts.items()):
        determinate = relation in {"overlap_confirmed", "nonoverlap_confirmed"}
        _add_metric(rows, study="S03", metric="actual_treatment_timing_relation", category=relation,
                    numerator=count, denominator=timing_assessable if determinate else temporal_counts.total(),
                    unknown=temporal_counts.total() - timing_assessable, unit="record_pair",
                    denominator_definition=("pairs with confirmable sequence or overlap" if determinate
                                            else "all actual-treatment pairs"),
                    all_cohort_denominator=cohort_n)
        eligible = (temporal_case_sets["overlap_confirmed"] | temporal_case_sets["nonoverlap_confirmed"]
                    if determinate else set().union(*temporal_case_sets.values()))
        _add_metric(rows, study="S03", metric="cases_with_actual_treatment_timing_relation", category=relation,
                    numerator=len(temporal_case_sets[relation]), denominator=len(eligible),
                    unknown=cohort_n - len(eligible),
                    denominator_definition="cases with at least one qualifying timing pair",
                    all_cohort_denominator=cohort_n)


def _assess_signal(record: dict[str, Any]) -> str:
    direction = record.get("direction")
    response = record.get("response_reported")
    interpretation = record.get("interpretation_reported")
    if record.get("interpretation_certainty") == "conflicting_documented":
        return "conflicting_source_statement"
    if interpretation in {"treatment_effect", "mixed_tumor_treatment_effect", "uncertain_recurrence_vs_effect"}:
        return "uncertain_or_possible_treatment_effect"
    worse = direction in {"new", "increased"} or response == "PD"
    better_or_stable = direction in {"decreased", "stable", "disappeared"} or response in {"CR", "PR", "SD"}
    if worse and better_or_stable:
        return "direction_response_conflict"
    if direction == "mixed" or response == "mixed":
        return "mixed"
    if worse:
        return "worse"
    if better_or_stable:
        return "stable_or_improved"
    return "unknown_or_not_evaluable"


def _bind_assessment_regimen(assessment: dict[str, Any], treatments: list[dict[str, Any]]) -> tuple[int | None, str]:
    assessment_day = _day(assessment.get("date"))
    if assessment_day is None:
        return None, "missing_day_precision"
    explicit = _normal(assessment.get("concurrent_regimen_raw"))
    matches = []
    date_confirmed = []
    for row in treatments:
        if not _system(row) or (explicit and _normal(row.get("regimen_raw")) != explicit):
            continue
        start, end = _date_range(row.get("start")), _date_range(row.get("end"))
        if (start and assessment_day < start[0]) or (end and assessment_day > end[1]):
            continue
        matches.append(row)
        if start and end and start[1] <= assessment_day <= end[0]:
            date_confirmed.append(row)
    if explicit and len(matches) == 1:
        return matches[0]["record_index"], "explicit_unique"
    if explicit:
        return None, "explicit_ambiguous" if matches else "explicit_unmatched_or_outside_stage"
    if len(date_confirmed) == 1 and len(matches) == 1:
        return date_confirmed[0]["record_index"], "date_covered_unique"
    return None, "date_covered_ambiguous" if date_confirmed else "date_coverage_unknown"


def _treatment_changed_between(start: date, end: date, treatment_id: int,
                               extraction: dict[str, Any]) -> bool:
    for index, treatment in enumerate(extraction.get("treatments", [])):
        if index == treatment_id or not _actual(treatment) or not _system(treatment):
            continue
        for field in ("start", "end"):
            bounds = _date_range(treatment.get(field))
            if bounds and start < bounds[0] <= bounds[1] < end:
                return True
    for decision in extraction.get("documented_decisions", []):
        if (decision.get("domain") not in {"systemic", "multimodal"}
                or decision.get("status") != "documented_implementation"
                or decision.get("action") not in {"switch", "hold", "stop", "start"}):
            continue
        bounds = _date_range(decision.get("date"))
        if bounds and start < bounds[0] <= bounds[1] < end:
            return True
    return False


def _closest_assessment_pairs(brain: list[dict[str, Any]], extracranial: list[dict[str, Any]],
                              max_days: int, extraction: dict[str, Any], treatments: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    bound_brain = []
    bound_extra = []
    bind_failures = []
    for side, assessments, output in (("brain", brain, bound_brain), ("extracranial", extracranial, bound_extra)):
        for record in assessments:
            day = _day(record.get("date"))
            if day is None:
                bind_failures.append({"side": side, "record": record, "reason": "missing_day_precision"})
                continue
            signal = _assess_signal(record)
            regimen_id, bind_status = _bind_assessment_regimen(record, treatments)
            if regimen_id is None:
                bind_failures.append({"side": side, "record": record, "reason": bind_status})
                continue
            if signal in {"direction_response_conflict", "conflicting_source_statement",
                          "uncertain_or_possible_treatment_effect", "mixed", "unknown_or_not_evaluable"}:
                bind_failures.append({"side": side, "record": record, "reason": signal})
                continue
            output.append({"record": record, "day": day,
                           "signal": signal, "regimen_id": regimen_id})
    edges = []
    for brain_row in bound_brain:
        for extra_row in bound_extra:
            rejected_pair = {"side": "pair", "records": [brain_row["record"], extra_row["record"]]}
            if brain_row["regimen_id"] != extra_row["regimen_id"]:
                bind_failures.append({**rejected_pair, "reason": "different_regimen_stage"})
                continue
            gap = abs((brain_row["day"] - extra_row["day"]).days)
            if gap > max_days:
                bind_failures.append({**rejected_pair, "reason": "outside_prespecified_window"})
                continue
            early, late = sorted((brain_row["day"], extra_row["day"]))
            if _treatment_changed_between(early, late, brain_row["regimen_id"], extraction):
                bind_failures.append({**rejected_pair, "reason": "documented_systemic_change_between_assessments"})
                continue
            edges.append({"brain": brain_row, "extracranial": extra_row, "gap_days": gap,
                          "ambiguous": False})
    selected: list[dict[str, Any]] = []
    remaining = edges
    used_brain: set[int] = set()
    used_extra: set[int] = set()
    while remaining:
        remaining = [edge for edge in remaining
                     if edge["brain"]["record"]["record_index"] not in used_brain
                     and edge["extracranial"]["record"]["record_index"] not in used_extra]
        if not remaining:
            break
        best_gap = min(edge["gap_days"] for edge in remaining)
        best = [edge for edge in remaining if edge["gap_days"] == best_gap]
        brain_counts = Counter(edge["brain"]["record"]["record_index"] for edge in best)
        extra_counts = Counter(edge["extracranial"]["record"]["record_index"] for edge in best)
        ambiguous_brain = {index for index, count in brain_counts.items() if count > 1}
        ambiguous_extra = {index for index, count in extra_counts.items() if count > 1}
        if ambiguous_brain or ambiguous_extra:
            ambiguous_edges = [edge for edge in best
                               if edge["brain"]["record"]["record_index"] in ambiguous_brain
                               or edge["extracranial"]["record"]["record_index"] in ambiguous_extra]
            unvisited = set(range(len(ambiguous_edges)))
            while unvisited:
                component = set()
                component_brain = set()
                component_extra = set()
                pending = [min(unvisited)]
                while pending:
                    edge_index = pending.pop()
                    if edge_index not in unvisited:
                        continue
                    unvisited.remove(edge_index)
                    component.add(edge_index)
                    edge = ambiguous_edges[edge_index]
                    brain_id = edge["brain"]["record"]["record_index"]
                    extra_id = edge["extracranial"]["record"]["record_index"]
                    component_brain.add(brain_id)
                    component_extra.add(extra_id)
                    for other_index in tuple(unvisited):
                        other = ambiguous_edges[other_index]
                        if (other["brain"]["record"]["record_index"] in component_brain
                                or other["extracranial"]["record"]["record_index"] in component_extra):
                            pending.append(other_index)
                options = sorted((ambiguous_edges[index] for index in component),
                                 key=lambda item: (item["brain"]["day"], item["extracranial"]["day"],
                                                   item["brain"]["record"]["record_index"],
                                                   item["extracranial"]["record"]["record_index"]))
                selected.append({**options[0], "ambiguous": True, "tie_records": [
                    record for option in options for record in (option["brain"]["record"], option["extracranial"]["record"])
                ]})
                used_brain.update(component_brain)
                used_extra.update(component_extra)
            continue
        edge = sorted(best, key=lambda item: (item["brain"]["day"], item["extracranial"]["day"],
                                               item["brain"]["record"]["record_index"],
                                               item["extracranial"]["record"]["record_index"]))[0]
        used_brain.add(edge["brain"]["record"]["record_index"])
        used_extra.add(edge["extracranial"]["record"]["record_index"])
        selected.append(edge)
    return selected, bind_failures


def _s04_category(pair: dict[str, Any]) -> str:
    if pair.get("ambiguous"):
        return "ambiguous_tie_excluded"
    brain_signal = pair["brain"]["signal"]
    extra_signal = pair["extracranial"]["signal"]
    if brain_signal == "worse" and extra_signal == "stable_or_improved":
        return "CNS_worse_extracranial_stable_or_improved"
    if extra_signal == "worse" and brain_signal == "stable_or_improved":
        return "extracranial_worse_CNS_stable_or_improved"
    return "same_direction"


def _local_intervention_status(pair: dict[str, Any], treatments: list[dict[str, Any]]) -> str:
    local = [record for record in treatments if _local_cns(record)]
    if not local:
        return "none_documented"
    early, late = sorted((pair["brain"]["day"], pair["extracranial"]["day"]))
    regimen_name = None
    for record in treatments:
        if record.get("record_index") == pair["brain"]["regimen_id"]:
            regimen_name = _normal(record.get("regimen_raw"))
            break
    uncertain = False
    for treatment in local:
        concurrent_text = _normal(treatment.get("concurrent_treatment_raw"))
        start, end = _treatment_bounds(treatment)
        if (start and start[0] > late) or (end and end[1] < early):
            continue
        if regimen_name and concurrent_text == regimen_name:
            if start and early <= start[0] <= start[1] <= late:
                return "explicitly_concurrent_within_pair_window"
        if start and end and max(start[1], early) <= min(end[0], late):
            return "date_overlap_confirmed"
        if start and early <= start[0] <= start[1] <= late:
            return "intervention_start_within_pair_window"
        uncertain = True
    return "timing_unknown" if uncertain else "no_synchronous_local_intervention_documented"


def _summarize_s04(rows: list[dict[str, Any]], cases: dict[str, dict[str, Any]],
                   extractions: dict[str, dict[str, Any]], flat: dict[str, list[dict[str, Any]]],
                   linkages: list[dict[str, Any]] | None = None) -> None:
    cohort_n = len(cases)
    complete = _completed(extractions, cases)
    assessments = _by_case([row for row in flat["assessments"] if row["case_id"] in complete])
    treatments = _by_case([row for row in flat["treatments"] if row["case_id"] in complete])
    for window in (30, 14, 60):
        accepted: dict[str, list[dict[str, Any]]] = {}
        reject_records: Counter[str] = Counter()
        reject_pairs: Counter[str] = Counter()
        case_reasons: Counter[str] = Counter({"extraction_incomplete": cohort_n - len(complete)})
        ties = 0
        for case_id, extraction in complete.items():
            compartment_rows = [row for row in assessments.get(case_id, []) if row["scope"] == "compartment"]
            brain = [row for row in compartment_rows if row["compartment"] == "brain_parenchyma"]
            extra = [row for row in compartment_rows if row["compartment"] == "extracranial"]
            if not brain or not extra:
                case_reasons["missing_brain_or_extracranial_compartment_observations"] += 1
            pairs, rejected = _closest_assessment_pairs(brain, extra, window, extraction, treatments.get(case_id, []))
            valid = [pair for pair in pairs if not pair["ambiguous"]]
            ties += sum(pair["ambiguous"] for pair in pairs)
            if valid:
                accepted[case_id] = valid
            elif brain and extra:
                reasons = {failure["reason"] for failure in rejected}
                if pairs:
                    reasons.add("ambiguous_tie_excluded")
                case_reasons.update(reasons or {"no_unique_eligible_pair"})
            reject_records.update(failure["reason"] for failure in rejected if failure["side"] != "pair")
            reject_pairs.update(failure["reason"] for failure in rejected if failure["side"] == "pair")
            if linkages is not None:
                for failure in rejected:
                    records = failure["records"] if failure["side"] == "pair" else [failure["record"]]
                    linkages.append({"study_id": "S04", "case_id": case_id, "window_days": window,
                                     "classification": failure["reason"],
                                     "record_ids": [record["record_id"] for record in records]})
                for pair in pairs:
                    records = pair.get("tie_records", [pair["brain"]["record"], pair["extracranial"]["record"]])
                    regimen = treatments[case_id][pair["brain"]["regimen_id"]]
                    local_status = ("ambiguous_pair" if pair["ambiguous"]
                                    else _local_intervention_status(pair, treatments[case_id]))
                    linkages.append({"study_id": "S04", "case_id": case_id, "window_days": window,
                                     "classification": _s04_category(pair), "gap_days": pair["gap_days"],
                                     "record_ids": list(dict.fromkeys(record["record_id"] for record in records)),
                                     "linked_record_ids": [regimen["record_id"]],
                                     "local_intervention_status": local_status})
        case_count = len(accepted)
        pair_count = sum(len(pairs) for pairs in accepted.values())
        _add_metric(rows, study="S04", metric=f"cases_assessable_{window}_day_window",
                    category="same_regimen_compartment_pair", numerator=case_count, denominator=cohort_n,
                    unknown=cohort_n - case_count, all_cohort_denominator=cohort_n)
        for category in ("CNS_worse_extracranial_stable_or_improved",
                         "extracranial_worse_CNS_stable_or_improved", "same_direction", "either_discordance"):
            by_case = [
                [int(_s04_category(pair) == category or (
                    category == "either_discordance" and _s04_category(pair) != "same_direction"))
                 for pair in pairs]
                for pairs in accepted.values()
            ]
            _add_metric(rows, study="S04", metric=f"paired_observation_{window}_day_window",
                        category=category, numerator=sum(sum(values) for values in by_case) if pair_count else None,
                        denominator=pair_count, unit="record_pair",
                        denominator_definition="assessable one-to-one same-regimen compartment assessment pairs",
                        all_cohort_denominator=cohort_n)
            indicators = [int(any(values)) for values in by_case]
            _add_metric(rows, study="S04", metric=f"case_distribution_{window}_day_window",
                        category=category, numerator=sum(indicators) if case_count else None,
                        denominator=case_count, unknown=cohort_n - case_count,
                        denominator_definition="cases with at least one assessable paired observation",
                        all_cohort_denominator=cohort_n,
                        ci=_bootstrap_interval(indicators, 20261213 + window))
        if window != 30:
            continue
        _add_metric(rows, study="S04", metric="ambiguous_pair_groups", category="equal_distance_tie",
                    numerator=ties, denominator=pair_count + ties, unit="record_pair",
                    denominator_definition="assessable pairs and excluded tie groups",
                    all_cohort_denominator=cohort_n)
        local_status = Counter(_local_intervention_status(pair, treatments.get(case_id, []))
                               for case_id, pairs in accepted.items() for pair in pairs)
        for category, count in sorted(local_status.items()):
            _add_metric(rows, study="S04", metric="concurrent_local_intervention_status",
                        category=category, numerator=count, denominator=pair_count, unit="record_pair",
                        denominator_definition="assessable 30-day pairs", all_cohort_denominator=cohort_n)
        for metric, counts, unit in (("case_unassessability_reason", case_reasons, "case"),
                                     ("observation_exclusion_reason", reject_records, "record"),
                                     ("pair_candidate_exclusion_reason", reject_pairs, "record_pair")):
            denominator = cohort_n if unit == "case" else counts.total()
            for reason, count in sorted(counts.items()):
                _add_metric(rows, study="S04", metric=metric, category=reason, numerator=count,
                            denominator=denominator, unit=unit, all_cohort_denominator=cohort_n,
                            denominator_definition=("all selected cases; reasons can co-occur" if unit == "case"
                                                    else "excluded candidates of the same unit"))


def _treatment_bounds(treatment: dict[str, Any]) -> tuple[tuple[date, date] | None, tuple[date, date] | None]:
    start, end = _date_range(treatment.get("start")), _date_range(treatment.get("end"))
    single_surgery = treatment.get("category") == "neurosurgery" and treatment.get("modality") in {"resection", "biopsy"}
    single_radiation = treatment.get("category") == "radiotherapy" and treatment.get("radiation_fractions") == 1
    raw_end = treatment.get("end")
    if end is None and (single_surgery or single_radiation) and (not raw_end or raw_end.get("precision") == "unknown"):
        # The recorded date of a one-time intervention is a point event.
        end = start
    return start, end


def _overlap_classification(first: dict[str, Any], second: dict[str, Any]) -> str:
    first_start, first_end = _treatment_bounds(first)
    second_start, second_end = _treatment_bounds(second)
    if any(start and end and start[0] > end[1] for start, end in
           ((first_start, first_end), (second_start, second_end))):
        return "interval_ambiguous"
    if ((first_end and second_start and first_end[1] < second_start[0])
            or (second_end and first_start and second_end[1] < first_start[0])):
        return "nonoverlap_confirmed"
    if not all((first_start, first_end, second_start, second_end)):
        return "unknown_open_or_missing_boundary"
    if first_start[1] <= second_end[0] and second_start[1] <= first_end[0]:
        return "overlap_confirmed"
    return "interval_ambiguous"


def _assessment_overlap(first: dict[str, Any], second: dict[str, Any],
                        dates: list[tuple[date, date] | None]) -> tuple[str, list[int]]:
    first_start, first_end = _treatment_bounds(first)
    second_start, second_end = _treatment_bounds(second)
    if first_start and first_end and second_start and second_end:
        start = max(first_start[1], second_start[1])
        end = min(first_end[0], second_end[0])
        inside = [index for index, bounds in enumerate(dates) if bounds and start <= bounds[0] <= bounds[1] <= end]
        if inside:
            return "present", inside
    earliest = max((bounds[0] for bounds in (first_start, second_start) if bounds), default=date.min)
    latest = min((bounds[1] for bounds in (first_end, second_end) if bounds), default=date.max)
    if dates and all(bounds and (bounds[1] < earliest or bounds[0] > latest) for bounds in dates):
        return "outside", []
    return "unknown", []


def _possible_link(site: str, earlier: dict[str, Any]) -> bool:
    return bool(site) and site in {_normal(earlier.get("site_raw")), _normal(earlier.get("target_site_raw"))}


def _summarize_s05_s06(rows: list[dict[str, Any]], cases: dict[str, dict[str, Any]],
                       extractions: dict[str, dict[str, Any]], flat: dict[str, list[dict[str, Any]]],
                       linkages: list[dict[str, Any]] | None = None) -> None:
    cohort_n = len(cases)
    complete = _completed(extractions, cases)
    assessment_rows = _by_case([row for row in flat["assessments"] if row["case_id"] in complete])
    treatment_rows = _by_case([row for row in flat["treatments"] if row["case_id"] in complete])
    s05_categories: Counter[str] = Counter()
    s05_case_categories: dict[str, set[str]] = defaultdict(set)
    s05_candidate_cases: set[str] = set()
    s05_unknown: Counter[str] = Counter()
    s05_multiple_courses = 0
    s05_new_or_increased = 0
    s05_new_or_increased_cases: set[str] = set()
    pair_counts: Counter[str] = Counter()
    overlap_cases: set[str] = set()
    nonoverlap_cases: set[str] = set()
    both_exposure_cases: set[str] = set()
    concurrent_evaluable_cases: set[str] = set()
    concurrent_assessment_cases: set[str] = set()
    for case_id in sorted(complete):
        treatments = treatment_rows.get(case_id, [])
        assessments = assessment_rows.get(case_id, [])
        local_rt = [row for row in treatments if _actual(row) and row["category"] == "radiotherapy"
                    and row["target_compartment"] == "brain_parenchyma"]
        for assessment in assessments:
            if assessment["compartment"] != "brain_parenchyma" or assessment["scope"] != "lesion":
                continue
            relation = assessment["prior_local_treatment_relation"]
            if not local_rt and relation != "same_site_explicit":
                continue
            s05_candidate_cases.add(case_id)
            audit = None
            if linkages is not None:
                audit = {"study_id": "S05", "case_id": case_id, "record_ids": [assessment["record_id"]]}
                linkages.append(audit)
            if relation == "different_site_explicit":
                s05_unknown["explicit_different_site"] += 1
                if audit is not None:
                    audit["classification"] = "explicit_different_site"
                continue
            if relation != "same_site_explicit" or not _meaningful(assessment.get("site_raw")):
                s05_unknown["same_lesion_link_missing"] += 1
                if audit is not None:
                    audit["classification"] = "same_lesion_link_missing"
                continue
            site = _normal(assessment["site_raw"])
            assessment_date = _date_range(assessment["date"])
            preceding = []
            for radiation in local_rt:
                if not _possible_link(site, radiation):
                    continue
                # A closed course or a documented one-time intervention must precede assessment.
                _, radiation_end = _treatment_bounds(radiation)
                if radiation_end and assessment_date and radiation_end[1] < assessment_date[0]:
                    preceding.append(radiation)
            if not preceding:
                s05_unknown["no_same_site_radiotherapy_with_confirmable_sequence"] += 1
                if audit is not None:
                    audit["classification"] = "no_same_site_radiotherapy_with_confirmable_sequence"
                continue
            s05_multiple_courses += len(preceding) > 1
            if assessment["direction"] in {"new", "increased"}:
                s05_new_or_increased += 1
                s05_new_or_increased_cases.add(case_id)
            interpretation = assessment["interpretation_reported"]
            certainty = assessment["interpretation_certainty"]
            if certainty == "conflicting_documented":
                category = "conflicting_interpretation"
            elif interpretation in {"treatment_effect", "tumor_progression"} and certainty == "suspected_documented":
                category = f"suspected_{interpretation}"
            elif interpretation in {"treatment_effect", "tumor_progression"} and certainty == "confirmed_documented":
                category = f"documented_{interpretation}"
            elif interpretation in {
                "treatment_effect", "tumor_progression", "mixed_tumor_treatment_effect", "uncertain_recurrence_vs_effect"
            }:
                category = f"{interpretation}_certainty_unresolved" if interpretation in {
                    "treatment_effect", "tumor_progression"} else interpretation
            elif assessment["direction"] in {"new", "increased"}:
                category = "new_or_increased_interpretation_not_stated"
            elif assessment["direction"] in {"stable", "decreased", "disappeared", "mixed"}:
                category = assessment["direction"]
            else:
                category = "direction_or_interpretation_unreported"
            s05_categories[category] += 1
            s05_case_categories[category].add(case_id)
            if audit is not None:
                audit.update(classification=category, linked_record_ids=[record["record_id"] for record in preceding])

        systemic = [row for row in treatments if _system(row)]
        local = [row for row in treatments if _local_cns(row)]
        if not systemic or not local:
            continue
        both_exposure_cases.add(case_id)
        case_relations = set()
        assessment_relations = set()
        assessment_dates = [_date_range(row["date"]) for row in assessments]
        for left in local:
            for right in systemic:
                relation = _overlap_classification(left, right)
                if relation not in {"overlap_confirmed", "nonoverlap_confirmed"}:
                    left_text = _normal(left.get("concurrent_treatment_raw"))
                    right_text = _normal(right.get("concurrent_treatment_raw"))
                    if any((left_text, right_text)):
                        left_matches = [row for row in systemic if left_text and _normal(row["regimen_raw"]) == left_text
                                        and _overlap_classification(left, row) != "nonoverlap_confirmed"]
                        right_matches = [row for row in local if right_text and _normal(row["regimen_raw"]) == right_text
                                         and _overlap_classification(row, right) != "nonoverlap_confirmed"]
                        if left_matches == [right] or right_matches == [left]:
                            relation = "overlap_explicit_concurrent"
                        elif ((right in left_matches and len(left_matches) > 1)
                              or (left in right_matches and len(right_matches) > 1)):
                            relation = "explicit_concurrency_ambiguous"
                case_relations.add(relation)
                pair_counts[relation] += 1
                if relation != "nonoverlap_confirmed":
                    assessment_timing, inside = _assessment_overlap(left, right, assessment_dates)
                    assessment_relations.add(assessment_timing)
                else:
                    assessment_timing = "not_applicable"
                    inside = []
                if linkages is not None:
                    linkages.append({"study_id": "S06", "case_id": case_id, "classification": relation,
                                     "record_ids": [left["record_id"], right["record_id"]],
                                     "linked_record_ids": [assessments[index]["record_id"] for index in inside],
                                     "assessment_timing": assessment_timing})
        if case_relations & {"overlap_confirmed", "overlap_explicit_concurrent"}:
            overlap_cases.add(case_id)
            if "present" in assessment_relations or assessment_relations == {"outside"}:
                concurrent_evaluable_cases.add(case_id)
            if "present" in assessment_relations:
                concurrent_assessment_cases.add(case_id)
        elif case_relations == {"nonoverlap_confirmed"}:
            nonoverlap_cases.add(case_id)

    s05_assessable_cases = len(set().union(*s05_case_categories.values()))
    s05_records = s05_categories.total()
    s05_unknown_count = s05_unknown.total() - s05_unknown["explicit_different_site"]
    _add_metric(rows, study="S05", metric="cases_with_assessable_post_radiotherapy_observation",
                category="explicit_same_lesion_and_confirmable_sequence",
                numerator=s05_assessable_cases, denominator=cohort_n,
                unknown=cohort_n - len(complete) + len(s05_candidate_cases) - s05_assessable_cases,
                not_applicable=len(complete) - len(s05_candidate_cases),
                all_cohort_denominator=cohort_n)
    _add_metric(rows, study="S05", metric="assessability_among_candidate_cases",
                category="explicit_same_lesion_and_confirmable_sequence",
                numerator=s05_assessable_cases, denominator=len(s05_candidate_cases),
                unknown=len(s05_candidate_cases) - s05_assessable_cases,
                denominator_definition="completed cases with a brain lesion observation and candidate prior radiotherapy",
                all_cohort_denominator=cohort_n)
    _add_metric(rows, study="S05", metric="post_radiotherapy_observation_direction",
                category="new_or_increased", numerator=s05_new_or_increased, denominator=s05_records, unit="record",
                denominator_definition="brain parenchymal lesion observations after explicitly linked same-site radiotherapy",
                all_cohort_denominator=cohort_n,
                notes="Direction is counted separately from the documented interpretation distribution.")
    _add_metric(rows, study="S05", metric="cases_with_post_radiotherapy_observation_direction",
                category="new_or_increased", numerator=len(s05_new_or_increased_cases), denominator=s05_assessable_cases,
                unknown=cohort_n - len(complete) + len(s05_candidate_cases) - s05_assessable_cases,
                not_applicable=len(complete) - len(s05_candidate_cases), all_cohort_denominator=cohort_n,
                denominator_definition="cases with an assessable same-lesion post-radiotherapy observation")
    for category, count in sorted(s05_categories.items()):
        _add_metric(rows, study="S05", metric="post_local_radiotherapy_assessment", category=category,
                    numerator=count, denominator=s05_records, unknown=s05_unknown_count, unit="record",
                    denominator_definition="brain parenchymal lesion observations after explicitly linked same-site radiotherapy",
                    all_cohort_denominator=cohort_n)
        _add_metric(rows, study="S05", metric="cases_with_post_radiotherapy_category", category=category,
                    numerator=len(s05_case_categories[category]), denominator=s05_assessable_cases,
                    unknown=cohort_n - len(complete) + len(s05_candidate_cases) - s05_assessable_cases,
                    not_applicable=len(complete) - len(s05_candidate_cases),
                    denominator_definition="cases with an assessable same-lesion post-radiotherapy observation",
                    all_cohort_denominator=cohort_n)
    for category, count in sorted(s05_unknown.items()):
        _add_metric(rows, study="S05", metric="post_radiotherapy_pairing_exclusion", category=category,
                    numerator=count, denominator=s05_records + s05_unknown.total(), unit="record",
                    denominator_definition="brain lesion observations with candidate prior brain radiotherapy",
                    all_cohort_denominator=cohort_n)
    _add_metric(rows, study="S05", metric="post_radiotherapy_course_attribution",
                category="multiple_explicit_same_site_prior_courses",
                numerator=s05_multiple_courses, denominator=s05_records, unit="record",
                denominator_definition="brain parenchymal lesion observations after explicitly linked same-site radiotherapy",
                all_cohort_denominator=cohort_n)

    for relation, count in sorted(pair_counts.items()):
        _add_metric(rows, study="S06", metric="systemic_local_exposure_relation", category=relation,
                    numerator=count, denominator=pair_counts.total(), unit="record_pair",
                    denominator_definition="all pairs of actual systemic and CNS-local treatment records",
                    all_cohort_denominator=cohort_n)
    assessable_cases = overlap_cases | nonoverlap_cases
    unknown_cases = len(both_exposure_cases - assessable_cases)
    other_cases = len(complete) - len(both_exposure_cases)
    incomplete = cohort_n - len(complete)
    _add_metric(rows, study="S06", metric="cases_with_both_actual_exposure_types",
                category="systemic_and_CNS_local", numerator=len(both_exposure_cases), denominator=cohort_n,
                unknown=incomplete, all_cohort_denominator=cohort_n)
    _add_metric(rows, study="S06", metric="cases_with_assessable_exposure_relation",
                category="overlap_or_nonoverlap_determinable", numerator=len(assessable_cases),
                denominator=len(both_exposure_cases), unknown=unknown_cases + incomplete,
                not_applicable=other_cases, denominator_definition="cases with both actual exposure types",
                all_cohort_denominator=cohort_n)
    for category, ids in (("overlap", overlap_cases), ("nonoverlap", nonoverlap_cases)):
        _add_metric(rows, study="S06", metric="case_exposure_overlap", category=category,
                    numerator=len(ids) if assessable_cases else None, denominator=len(assessable_cases),
                    unknown=unknown_cases + incomplete, not_applicable=other_cases,
                    denominator_definition="cases with both actual exposure types and a confirmable time relationship",
                    all_cohort_denominator=cohort_n,
                    ci=_bootstrap_interval([int(case_id in ids) for case_id in sorted(assessable_cases)], 20261219))
    _add_metric(rows, study="S06", metric="cases_with_concurrent_assessment",
                category="assessment_in_confirmed_systemic_and_local_intersection",
                numerator=len(concurrent_assessment_cases) if concurrent_evaluable_cases else None,
                denominator=len(concurrent_evaluable_cases),
                unknown=len(overlap_cases - concurrent_evaluable_cases) + unknown_cases + incomplete,
                not_applicable=other_cases + len(nonoverlap_cases),
                denominator_definition="overlap cases with assessment timing provably inside or outside the exposure intersection",
                all_cohort_denominator=cohort_n)


def _summarize_s07(rows: list[dict[str, Any]], cases: dict[str, dict[str, Any]],
                   extractions: dict[str, dict[str, Any]], flat: dict[str, list[dict[str, Any]]]) -> None:
    cohort_n = len(cases)
    complete_ids = set(_completed(extractions, cases))
    decisions = [row for row in flat["documented_decisions"] if row["case_id"] in complete_ids]
    decision_counts = Counter((row.get("domain", "other"), row.get("action", "other"),
                               row.get("status", "unclear")) for row in decisions)
    for (domain, action, status), count in sorted(decision_counts.items()):
        _add_metric(rows, study="S07", metric="documented_adjustment_record", category=f"{domain}|{action}|{status}",
                    numerator=count, denominator=len(decisions), unit="record",
                    denominator_definition="extracted documented_decisions records in completed cases",
                    all_cohort_denominator=cohort_n,
                    notes="Recommendations, decisions, implementations, and declines remain separate.")
    reason_records = sum(bool(row.get("reason_raw")) for row in decisions)
    _add_metric(rows, study="S07", metric="explicit_reason_recorded", category="reason_raw_present",
                numerator=reason_records, denominator=len(decisions), unit="record",
                unknown=len(decisions) - reason_records,
                denominator_definition="extracted documented_decisions records in completed cases",
                all_cohort_denominator=cohort_n)
    decision_cases = _by_case(decisions)
    _add_metric(rows, study="S07", metric="cases_with_documented_adjustment", category="any_status",
                numerator=len(decision_cases), denominator=cohort_n,
                unknown=cohort_n - len(decision_cases), all_cohort_denominator=cohort_n)
    for category in sorted({row["status"] for row in decisions}):
        _add_metric(rows, study="S07", metric="cases_with_documented_adjustment_status", category=category,
                    numerator=_case_count(decision_cases, lambda row: row["status"] == category),
                    denominator=len(decision_cases), unknown=cohort_n - len(decision_cases),
                    denominator_definition="cases with at least one documented adjustment",
                    all_cohort_denominator=cohort_n)


def _meaningful(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return value.strip().casefold() not in {"", "unknown", "not_stated", "not stated", "unclear"}
    return True


def _summarize_s08(rows: list[dict[str, Any]], cases: dict[str, dict[str, Any]],
                   extractions: dict[str, dict[str, Any]], flat: dict[str, list[dict[str, Any]]]) -> None:
    cohort_n = len(cases)
    complete_ids = set(_completed(extractions, cases))
    by_field_case = {field: _by_case([row for row in flat[field] if row["case_id"] in complete_ids])
                     for field in COHORT_ARRAY_FIELDS}
    coverage_predicates = {
        "primary_cancer_or_histology": lambda case_id: any(
            _meaningful(row.get("primary_site_raw")) or _meaningful(row.get("histology_raw"))
            for row in by_field_case["cancers"].get(case_id, [])),
        "histology": lambda case_id: any(
            _meaningful(row.get("histology_raw")) for row in by_field_case["cancers"].get(case_id, [])),
        "marker_result_and_specimen_site": lambda case_id: any(
            all(_meaningful(row.get(key)) for key in ("marker", "result_raw", "specimen_site_raw"))
            for row in by_field_case["biomarkers"].get(case_id, [])),
        "prior_actual_regimen": lambda case_id: any(
            _system(row) and _meaningful(row.get("regimen_raw"))
            for row in by_field_case["treatments"].get(case_id, [])),
        "prior_actual_treatment_line_reported": lambda case_id: any(
            _system(row) and _meaningful(row.get("line_reported"))
            for row in by_field_case["treatments"].get(case_id, [])),
        "CNS_compartment_and_state": lambda case_id: any(
            row.get("compartment") in {"brain_parenchyma", "leptomeningeal", "spinal_non_LM", "CNS_unspecified"}
            and row.get("status") != "unknown" for row in by_field_case["disease_sites"].get(case_id, []))
            or any(row.get("compartment") in {"brain_parenchyma", "leptomeningeal", "spinal_non_LM", "CNS_unspecified"}
                   and (row.get("direction") not in {"not_stated", "not_evaluable"}
                        or row.get("response_reported") not in {"not_stated", "NE"})
                   for row in by_field_case["assessments"].get(case_id, [])),
        "neurologic_symptoms": lambda case_id: any(
            row.get("neurologic_symptoms") != "unknown" or _meaningful(row.get("symptom_raw"))
            for row in by_field_case["clinical_statuses"].get(case_id, [])),
        "KPS_or_ECOG": lambda case_id: any(
            isinstance(row.get("KPS"), (int, float)) or isinstance(row.get("ECOG"), (int, float))
            for row in by_field_case["clinical_statuses"].get(case_id, [])),
        "prior_local_intervention": lambda case_id: any(
            _local_cns(row) for row in by_field_case["treatments"].get(case_id, [])),
        "documented_drug_toxicity": lambda case_id: any(
            _meaningful(row.get("toxicity_raw")) for row in by_field_case["clinical_statuses"].get(case_id, []))
            or any(_actual(row) and row.get("stop_reason") == "toxicity"
                   for row in by_field_case["treatments"].get(case_id, [])),
    }
    for variable, predicate in coverage_predicates.items():
        covered = sum(predicate(case_id) for case_id in complete_ids)
        _add_metric(rows, study="S08", metric="evidence_applicability_field_coverage",
                    category=variable, numerator=covered, denominator=cohort_n,
                    unknown=cohort_n - covered, not_applicable=0,
                    denominator_definition="all selected cohort cases; not documented is treated as unknown",
                    all_cohort_denominator=cohort_n,
                    notes=f"Completed extractions: {len(complete_ids)}. No trial matching or clinical applicability judgment was performed.")


def _summarize_s09(rows: list[dict[str, Any]], cases: dict[str, dict[str, Any]],
                   extractions: dict[str, dict[str, Any]], flat: dict[str, list[dict[str, Any]]],
                   linkages: list[dict[str, Any]] | None = None) -> None:
    cohort_n = len(cases)
    complete = _completed(extractions, cases)
    kind_categories = pipeline.SCHEMA["$defs"]["followup"]["properties"]["kind"]["enum"]
    materials: Counter[str] = Counter()
    order_counts: Counter[tuple[str, str]] = Counter()
    kind_cases: dict[str, set[str]] = defaultdict(set)
    ordered_cases: dict[str, set[str]] = defaultdict(set)
    linked_cases: dict[str, set[str]] = defaultdict(set)
    for case_id, extraction in complete.items():
        events = [(record, f"{case_id}:{field}:{index:04d}", interval)
                  for field in ("cancers", "disease_sites", "assessments", "treatments", "clinical_statuses",
                                "documented_decisions")
                  for index, record in enumerate(extraction[field], 1) if field != "treatments" or _actual(record)
                  for name in DATE_FIELDS[field] if (interval := _date_range(record[name])) is not None]
        for index, followup in enumerate(extraction["followups"], 1):
            kind = followup["kind"]
            materials[kind] += 1
            kind_cases[kind].add(case_id)
            bounds = _date_range(followup["date"])
            earlier = [(record, record_id) for record, record_id, interval in events if bounds and interval[1] < bounds[0]]
            raw_relation = _normal(followup.get("related_prior_event_raw"))
            site = _normal(followup.get("site_raw"))
            # An explicit relation must bind its wording to one earlier event in the extraction.
            # Site agreement and date order alone are weaker observations.
            linked = {
                record_id for record, record_id in earlier
                if raw_relation and any(raw_relation == _normal(record.get(key))
                                        for key in ("regimen_raw", "clinical_statement_raw", "action_raw", "symptom_raw"))
                and (not site or _possible_link(site, record))
            }
            if not earlier:
                category = "sequence_not_assessable"
            elif len(linked) == 1:
                category = "explicit_prior_event_link_and_later_date"
                linked_cases[kind].add(case_id)
                ordered_cases[kind].add(case_id)
            else:
                category = ("same_site_wording_and_later_date" if any(_possible_link(site, record) for record, _ in earlier)
                            else "later_date_only_relationship_unproven")
                ordered_cases[kind].add(case_id)
            order_counts[kind, category] += 1
            if linkages is not None:
                linkages.append({"study_id": "S09", "case_id": case_id, "classification": category,
                                 "record_ids": [f"{case_id}:followups:{index:04d}"],
                                 "linked_record_ids": sorted(linked) if len(linked) == 1 else [],
                                 "ambiguous_record_ids": sorted(linked) if len(linked) > 1 else [],
                                 "earlier_record_ids": sorted({record_id for _, record_id in earlier})})
    for kind in kind_categories:
        _add_metric(rows, study="S09", metric="followup_material_type", category=kind,
                    numerator=materials[kind], denominator=materials.total(), unit="record",
                    denominator_definition="all follow-up records in completed cases",
                    all_cohort_denominator=cohort_n)
        _add_metric(rows, study="S09", metric="cases_with_followup_material", category=kind,
                    numerator=len(kind_cases[kind]), denominator=cohort_n,
                    unknown=cohort_n - len(kind_cases[kind]), all_cohort_denominator=cohort_n)
        _add_metric(rows, study="S09", metric="cases_with_ordered_followup", category=kind,
                    numerator=len(ordered_cases[kind]), denominator=len(kind_cases[kind]),
                    unknown=cohort_n - len(ordered_cases[kind]),
                    denominator_definition="cases with follow-up material of this type",
                    all_cohort_denominator=cohort_n)
        _add_metric(rows, study="S09", metric="cases_with_explicit_prior_event_link", category=kind,
                    numerator=len(linked_cases[kind]) if ordered_cases[kind] else None,
                    denominator=len(ordered_cases[kind]), unknown=cohort_n - len(ordered_cases[kind]),
                    denominator_definition="cases with follow-up material of this type and confirmable later timing",
                    all_cohort_denominator=cohort_n,
                    notes="Exact explicit relation binding and date order required. Clinical review remains pending.")
        for category in ("sequence_not_assessable", "later_date_only_relationship_unproven",
                         "same_site_wording_and_later_date", "explicit_prior_event_link_and_later_date"):
            if materials[kind]:
                _add_metric(rows, study="S09", metric="followup_temporal_linkage", category=f"{kind}|{category}",
                            numerator=order_counts[kind, category], denominator=materials[kind], unit="record",
                            denominator_definition="follow-up records of this type",
                            all_cohort_denominator=cohort_n)
    for metric, groups in (("any_followup_material", kind_cases), ("any_ordered_followup", ordered_cases),
                           ("any_explicit_prior_event_link", linked_cases)):
        count = len(set().union(*groups.values()))
        _add_metric(rows, study="S09", metric=metric, category="all_material_types",
                    numerator=count, denominator=cohort_n, unknown=cohort_n - count,
                    all_cohort_denominator=cohort_n)
    ordered_n = len(set().union(*ordered_cases.values()))
    _add_metric(rows, study="S09", metric="explicit_link_among_ordered_cases", category="all_material_types",
                numerator=len(set().union(*linked_cases.values())) if ordered_n else None,
                denominator=ordered_n, unknown=cohort_n - ordered_n,
                denominator_definition="cases with any follow-up material and confirmable later timing",
                all_cohort_denominator=cohort_n)


def _make_source(case_row: dict[str, Any]) -> pipeline.CaseSource:
    paragraphs = tuple(pipeline.SourceParagraph(
        paragraph["source_id"], paragraph["text"], paragraph["start"], paragraph["end"])
        for paragraph in case_row.get("source_paragraphs", []))
    return pipeline.CaseSource(
        case_id=case_row["case_id"], dataset=case_row.get("dataset", "unknown"),
        patient_id=case_row.get("source_mapping_key"), source_file=case_row.get("source_file", "unknown"),
        source_sha256=case_row.get("input_sha256", ""), text=case_row.get("source_text", ""),
        paragraphs=paragraphs, source_kind=case_row.get("source_kind", "unknown"))


def _record_has_unknown_value(record: dict[str, Any]) -> bool:
    for value in record.values():
        if value is None or (isinstance(value, str) and value in {"unknown", "not_stated", "unclear"}):
            return True
        if isinstance(value, list) and any(item is None for item in value):
            return True
    return False


REVIEW_SEED = 20261213
OMISSION_FACTS = ("actual_treatment", "assessment_observation", "neurologic_status", "documented_decision")
BACKCHECK_ISSUES = ("date", "direction", "interpretation", "concurrency", "decision", "provenance", "site_link", "treatment")


def _unique_reviews(entries: list[dict[str, Any]], keys: tuple[str, ...],
                    selected: set[tuple[Any, ...]]) -> tuple[list[dict[str, Any]], int]:
    matched = {}
    conflicting = set()
    for entry in entries:
        key = tuple(entry.get(name) for name in keys)
        if key in selected:
            previous = matched.setdefault(key, entry)
            if previous != entry:
                conflicting.add(key)
    return [entry for key, entry in matched.items() if key not in conflicting], len(conflicting)


def _omission_audit(quality_dir: Path, scope: str, cases: dict[str, dict[str, Any]],
                   rows: list[dict[str, Any]]) -> dict[str, int]:
    # Source-first sample. Include selected cases with partial or failed extractions.
    case_ids = random.Random(REVIEW_SEED).sample(sorted(cases), min(10, len(cases)))
    packets = []
    for case_id in case_ids:
        case = cases[case_id]
        text = case.get("source_text") or ""
        section = re.search(r"(?m)^### 现病史[^\S\n]*\n", text)
        if section:
            start = section.end()
            next_section = re.search(r"(?m)^### ", text[start:])
            end = min(start + 500, start + next_section.start() if next_section else len(text))
        elif case.get("source_kind") == "archived_patient_source" and text:
            start, end = 0, min(500, len(text))
        else:
            continue
        packets.append({"case_id": case_id, "start": start, "end": end, "source_text": text[start:end]})
    sample = {"seed": REVIEW_SEED, "rule": "10 selected cases, first 500 characters of the current illness field",
              "packets": packets}
    pipeline.atomic_write_json(quality_dir / f"{scope}_omission_audit_packets.private.json", sample)
    checks = _read_json(quality_dir / f"{scope}_omission_backcheck.private.json", {})
    selected = {(packet["case_id"], packet["start"], packet["end"]) for packet in packets}
    candidates = [entry for entry in checks.get("window_reviews", [])
                  if all(fact.get("kind") in OMISSION_FACTS and type(fact.get("found")) is bool
                         for fact in entry.get("facts", []))]
    reviewed, conflicting = _unique_reviews(candidates, ("case_id", "start", "end"), selected)
    facts = Counter()
    matches = Counter()
    windows_with_omission = 0
    for entry in reviewed:
        windows_with_omission += any(not fact["found"] for fact in entry["facts"])
        facts.update(fact["kind"] for fact in entry["facts"])
        matches.update(fact["kind"] for fact in entry["facts"] if fact["found"])
    for kind in OMISSION_FACTS:
        if facts[kind]:
            _add_metric(rows, study="S10", metric="codex_fixed_window_fact_coverage", category=kind,
                        numerator=matches[kind], denominator=facts[kind], unit="record",
                        denominator_definition="source facts manually enumerated from fixed audit windows",
                        all_cohort_denominator=len(cases),
                        notes="Candidate presence in completed or partial output. Clinical recall remains unvalidated.")
    return {"sampled_cases": len(case_ids), "available_windows": len(packets), "reviewed_windows": len(reviewed),
            "windows_with_omission": windows_with_omission, "facts_reviewed": facts.total(),
            "facts_found_in_candidate": matches.total(), "conflicting_review_keys": conflicting}


def _s10_quality(run_dir: Path, scope: str, rows: list[dict[str, Any]],
                 cases: dict[str, dict[str, Any]], extractions: dict[str, dict[str, Any]],
                 flat: dict[str, list[dict[str, Any]]], scope_info: dict[str, Any]) -> dict[str, Any]:
    complete = _completed(extractions, cases)
    schema_issue_count = 0
    provenance_count = 0
    located_provenance_keys: set[tuple[str, str, int, int]] = set()
    source_offset_occurrences = 0
    invalid_case_count = 0
    for case_id, extraction in complete.items():
        case = cases[case_id]
        source = _make_source(case)
        issues, offsets = pipeline.validate_extraction(extraction, source)
        schema_issue_count += len(issues)
        invalid_case_count += bool(issues)
        source_offset_occurrences += len(offsets)
        located_provenance_keys.update((case_id, item["record_field"], item["record_index"], item["provenance_index"])
                                       for item in offsets)
        provenance_count += sum(
            len(record.get("provenance", []))
            for field in COHORT_ARRAY_FIELDS for record in extraction.get(field, [])
            if isinstance(record, dict) and isinstance(record.get("provenance"), list))
    attempts = [attempt for case in cases.values() for attempt in case.get("attempts", [])]
    error_counts = Counter(attempt.get("error_type") or "missing_error_or_model_receipt"
                           for attempt in attempts if attempt.get("status") != "completed")
    returned_model_ids = Counter(attempt["returned_model_id"] for attempt in attempts
                                 if attempt.get("returned_model_id") == pipeline.MODEL_ID)
    reported_reasoning = [attempt["reasoning_tokens"] for attempt in attempts
                          if isinstance(attempt.get("reasoning_tokens"), int)]
    unresolved = Counter()
    for case in cases.values():
        for issue in case.get("validation_issues") or []:
            message = issue.get("message", "")
            if "valid calendar date" in message:
                unresolved["calendar_date_or_precision"] += 1
            elif "exact continuous substring" in message:
                unresolved["unlocated_quote"] += 1
            elif "reference only paragraphs" in message:
                unresolved["out_of_scope_source_id"] += 1
            else:
                unresolved["other_schema_or_validation_issue"] += 1
    input_values = [attempt.get("input_tokens") for attempt in attempts if isinstance(attempt.get("input_tokens"), int)]
    output_values = [attempt.get("output_tokens") for attempt in attempts if isinstance(attempt.get("output_tokens"), int)]
    elapsed_values = [attempt.get("elapsed_seconds") for attempt in attempts
                      if isinstance(attempt.get("elapsed_seconds"), (int, float))]
    failed_calls = sum(attempt.get("status") != "completed" for attempt in attempts)
    local_repairs = sum(attempt.get("request_kind") == "targeted_local_repair" for attempt in attempts)
    duplicate_possible = sum(bool(attempt.get("duplicate_possible")) for attempt in attempts)
    unknown_input_usage = sum(attempt.get("input_tokens") is None for attempt in attempts)
    unknown_output_usage = sum(attempt.get("output_tokens") is None for attempt in attempts)
    duplicate_records = 0
    conflict_records = 0
    incomplete_records = 0
    total_records = 0
    for field in COHORT_ARRAY_FIELDS:
        per_case = _by_case([row for row in flat[field] if row["case_id"] in complete])
        seen = set()
        for case_id, field_rows in per_case.items():
            for record in field_rows:
                total_records += 1
                incomplete_records += _record_has_unknown_value(record)
                semantic = {key: value for key, value in record.items()
                            if key not in {"case_id", "record_id", "input_sha256", "extraction_status",
                                          "record_index", "provenance", "source_offsets"}}
                fingerprint = (case_id, field, pipeline.sha256_bytes(pipeline.canonical_json(semantic).encode()))
                if fingerprint in seen:
                    duplicate_records += 1
                seen.add(fingerprint)
        if field == "conflicts":
            conflict_records = sum(len(group) for group in per_case.values())
    _add_metric(rows, study="S10", metric="schema_and_semantic_validation", category="completed_cases_without_issues",
                numerator=len(complete) - invalid_case_count, denominator=len(cases),
                unknown=len(cases) - len(complete), denominator_definition="all selected source cases",
                all_cohort_denominator=len(cases), notes="Includes fixed schema, date precision, case_id, and exact source quote checks.")
    _add_metric(rows, study="S10", metric="valid_provenance_quote_rate", category="exact_continuous_substring",
                numerator=len(located_provenance_keys), denominator=provenance_count,
                unknown=None, unit="provenance", denominator_definition="provenance entries in completed extractions",
                all_cohort_denominator=len(cases),
                notes="A quote repeated in the source may map to multiple exact offsets; entries remain traceable by source_id and quote.")
    _add_metric(rows, study="S10", metric="records_with_null_or_unknown_values", category="any_unknown_field",
                numerator=incomplete_records, denominator=total_records,
                unknown=None, unit="record", denominator_definition="all records in completed extractions",
                all_cohort_denominator=len(cases),
                notes="Schema-valid unknowns are not structural errors.")
    _add_metric(rows, study="S10", metric="duplicate_semantic_record_count", category="exact_duplicate_within_case_and_array",
                numerator=duplicate_records, denominator=total_records,
                unit="record", denominator_definition="all records in completed extractions",
                all_cohort_denominator=len(cases))
    _add_metric(rows, study="S10", metric="explicit_conflict_record_count", category="conflicts_array",
                numerator=conflict_records, denominator=total_records,
                unit="record", denominator_definition="all records in completed extractions",
                all_cohort_denominator=len(cases))
    _add_metric(rows, study="S10", metric="provider_call_count", category="all_attempts",
                numerator=len(attempts), denominator=len(cases), unit="record_count",
                denominator_definition="selected source cases; count per case", all_cohort_denominator=len(cases))
    for metric, values, unknown in (("input_tokens", input_values, unknown_input_usage),
                                    ("output_tokens", output_values, unknown_output_usage),
                                    ("reasoning_tokens", reported_reasoning, len(attempts) - len(reported_reasoning)),
                                    ("elapsed_seconds", elapsed_values, len(attempts) - len(elapsed_values))):
        _add_metric(rows, study="S10", metric=f"provider_{metric}_total", category="reported_usage",
                    numerator=round(sum(values), 6) if values else None, denominator=len(attempts), unknown=unknown,
                    unit="usage_total", denominator_definition="all recorded Provider attempts",
                    all_cohort_denominator=len(cases))
    _add_metric(rows, study="S10", metric="provider_failed_attempts", category="noncompleted",
                numerator=failed_calls, denominator=len(attempts), unit="attempt",
                denominator_definition="all recorded Provider attempts", all_cohort_denominator=len(cases))
    _add_metric(rows, study="S10", metric="targeted_repair_attempts", category="local_structural_repair",
                numerator=local_repairs, denominator=len(attempts), unit="attempt",
                denominator_definition="all recorded Provider attempts", all_cohort_denominator=len(cases))
    _add_metric(rows, study="S10", metric="possibly_duplicate_transport_outcomes", category="outcome_unknown",
                numerator=duplicate_possible, denominator=len(attempts), unit="attempt",
                denominator_definition="all recorded Provider attempts", all_cohort_denominator=len(cases))

    _add_metric(rows, study="S10", metric="provider_model_receipt", category=pipeline.MODEL_ID,
                numerator=returned_model_ids[pipeline.MODEL_ID], denominator=len(attempts),
                unknown=len(attempts) - returned_model_ids[pipeline.MODEL_ID], unit="attempt",
                denominator_definition="all recorded Provider attempts", all_cohort_denominator=len(cases))
    for reason, count in sorted(unresolved.items()):
        _add_metric(rows, study="S10", metric="unresolved_extraction_findings", category=reason,
                    numerator=count, denominator=unresolved.total(), unit="record",
                    denominator_definition="unresolved final validation findings in incomplete cases",
                    all_cohort_denominator=len(cases))
    for field in COHORT_ARRAY_FIELDS:
        with_records = sum(bool(extraction[field]) for extraction in complete.values())
        _add_metric(rows, study="S10", metric="array_coverage", category=field,
                    numerator=with_records, denominator=len(complete), unknown=len(cases) - with_records,
                    denominator_definition="completed extraction cases",
                    all_cohort_denominator=len(cases))

    critical_fields = ("treatments", "assessments", "clinical_statuses", "documented_decisions")
    critical_records = [row for field in critical_fields for row in flat[field] if row["case_id"] in complete]
    seed = 20261213
    if len(critical_records) >= 50:
        audit_sample = random.Random(seed).sample(sorted(critical_records, key=lambda row: row["record_id"]), 50)
        sample_rule = "50 critical records sampled without replacement"
    elif len(complete) >= 10:
        sample_ids = random.Random(seed).sample(sorted(complete), 10)
        audit_sample = [row for field in critical_fields for row in flat[field] if row["case_id"] in sample_ids]
        sample_rule = "all critical records from 10 sampled cases; fewer than 50 candidate records"
    else:
        audit_sample = sorted(critical_records, key=lambda row: row["record_id"])
        sample_rule = "all critical records; cohort has fewer than 10 cases and 50 records"
    packets = []
    for row in audit_sample:
        case = cases[row["case_id"]]
        source_map = {item["source_id"]: item for item in case.get("source_paragraphs", [])}
        source_ids = sorted({source_id for provenance in row.get("provenance", [])
                             for source_id in provenance.get("source_ids", [])})
        packets.append({"record_id": row["record_id"], "case_id": row["case_id"],
                        "field": row["record_id"].split(":")[1], "record_index": row["record_index"],
                        "record": {key: value for key, value in row.items()
                                   if key not in {"input_sha256", "extraction_status"}},
                        "source_paragraphs": [source_map[source_id] for source_id in source_ids if source_id in source_map],
                        "checks": ["verbatim quote and source span", "date and precision", "record status and enums",
                                   "treatment actual versus planned", "assessment compartment and direction",
                                   "explicit negative versus unknown", "possible omitted critical source facts"]})
    quality_dir = run_dir / "quality"
    quality_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    quality_dir.chmod(0o700)
    pipeline.atomic_write_json(quality_dir / f"{scope}_audit_packets.private.json", packets)
    _write_csv(quality_dir / f"{scope}_audit_queue.private.csv", [
        {"record_id": row["record_id"], "case_id": row["case_id"], "field": row["record_id"].split(":")[1],
         "record_index": row["record_index"], "source_ids": sorted({source_id for provenance in row.get("provenance", [])
                                                                       for source_id in provenance.get("source_ids", [])}),
         "audit_status": "PI_DOCTOR_REVIEW_PENDING"}
        for row in audit_sample])
    backcheck_scope = "pilot" if scope_info["queue"]["stage"] == "pilot" else scope
    backchecks = _read_json(quality_dir / f"{backcheck_scope}_record_backcheck.private.json", {})
    packet_ids = {(packet["record_id"],) for packet in packets}
    reviewed, conflicting_reviews = _unique_reviews(
        backchecks.get("record_reviews", []), ("record_id",), packet_ids)
    flagged = [entry for entry in reviewed if entry["factual_discrepancy_types"]]
    omissions = _omission_audit(quality_dir, backcheck_scope, cases, rows)
    if reviewed:
        _add_metric(rows, study="S10", metric="codex_source_backcheck", category="records_with_factual_discrepancy",
                    numerator=len(flagged), denominator=len(reviewed), unknown=len(packets) - len(reviewed),
                    unit="record", denominator_definition="random critical extraction records reviewed against the source",
                    all_cohort_denominator=len(cases))
        issue_types = Counter(kind for entry in flagged for kind in set(entry["factual_discrepancy_types"])
                              if kind in BACKCHECK_ISSUES)
        for kind, count in sorted(issue_types.items()):
            _add_metric(rows, study="S10", metric="codex_backcheck_issue", category=kind,
                        numerator=count, denominator=len(reviewed), unknown=len(packets) - len(reviewed), unit="record",
                        denominator_definition="reviewed critical records; multiple issues can share a record",
                        all_cohort_denominator=len(cases))
    quality = {
        "scope": scope,
        "selected_case_count": len(cases),
        "completed_case_count": len(complete),
        "failed_or_partial_case_count": len(cases) - len(complete),
        "schema_date_case_id_or_provenance_issue_count": schema_issue_count,
        "invalid_completed_case_count": invalid_case_count,
        "provenance_entries": provenance_count,
        "valid_source_quote_entries": len(located_provenance_keys),
        "exact_source_offset_occurrences": source_offset_occurrences,
        "provider_attempt_count": len(attempts),
        "provider_failed_attempt_count": failed_calls,
        "provider_failure_types": dict(error_counts),
        "exact_model_receipts": returned_model_ids[pipeline.MODEL_ID],
        "reasoning_tokens_reported": sum(reported_reasoning),
        "reasoning_tokens_unknown_attempts": len(attempts) - len(reported_reasoning),
        "unresolved_extraction_findings": dict(unresolved),
        "targeted_local_repair_count": local_repairs,
        "input_tokens_reported": sum(input_values),
        "input_tokens_unknown_attempts": unknown_input_usage,
        "output_tokens_reported": sum(output_values),
        "output_tokens_unknown_attempts": unknown_output_usage,
        "elapsed_seconds_total": round(sum(elapsed_values), 6),
        "possibly_duplicate_transport_outcomes": duplicate_possible,
        "duplicate_semantic_records": duplicate_records,
        "explicit_conflict_records": conflict_records,
        "unknown_or_null_field_records": incomplete_records,
        "total_extracted_records": total_records,
        "manual_source_review_count": len(audit_sample),
        "codex_backchecked_record_count": len(reviewed),
        "codex_flagged_record_count": len(flagged),
        "codex_conflicting_record_review_keys": conflicting_reviews,
        "omission_audit": omissions,
        "manual_source_review_rule": sample_rule,
        "manual_source_review_status": "PENDING_PI_DOCTOR_REVIEW",
        "clinical_validation_status": "NOT_CLINICALLY_VALIDATED",
        "monetary_cost": "UNKNOWN",
    }
    queue = scope_info["queue"]
    stage = queue["stage"]
    selected_count = queue["case_count"]
    if stage in {"smoke", "pilot"}:
        if stage == "smoke":
            size_valid = 3 <= selected_count <= 5
        else:
            size_valid = (selected_count == queue["population_case_count"] if queue["population_case_count"] < 30
                          else 30 <= selected_count <= 50)
        quality.update({
            "pass": (
                size_valid and bool(selected_count) and len(complete) == selected_count
                and all(any(extraction[field] for field in COHORT_ARRAY_FIELDS) for extraction in complete.values())
                and not schema_issue_count and provenance_count == len(located_provenance_keys)
            ),
            "gate_scope": "fixed schema and exact-source technical verification",
            "queue_sha256": pipeline.sha256_bytes(scope_info["queue_path"].read_bytes()),
            "dispatch_policy": queue.get("dispatch_policy"),
        })
        pipeline.atomic_write_json(quality_dir / f"{stage}_gate.private.json", quality)
    pipeline.atomic_write_json(quality_dir / f"{scope}_quality.private.json", quality)
    _add_metric(rows, study="S10", metric="provider_monetary_cost", category="reported_currency_unavailable",
                numerator=None, denominator=len(attempts), unknown=len(attempts),
                unit="usage_total", denominator_definition="all recorded Provider attempts",
                all_cohort_denominator=len(cases))
    return quality


def _write_private_report(run_dir: Path, scope: str, rows: list[dict[str, Any]], quality: dict[str, Any],
                          cases: dict[str, dict[str, Any]]) -> None:
    path = run_dir / "analysis_private" / scope / "feasibility_report.private.md"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lines = [
        "# Experiment 1 feasibility report (private)",
        "",
        f"Scope: `{scope}`",
        f"Selected case count: {len(cases)}",
        f"Completed extractions: {quality['completed_case_count']}/{quality['selected_case_count']}",
        f"Technical issue count: {quality['schema_date_case_id_or_provenance_issue_count']}",
        f"Exact provenance entries: {quality['valid_source_quote_entries']}/{quality['provenance_entries']}",
        f"Provider attempts: {quality['provider_attempt_count']}; failed: {quality['provider_failed_attempt_count']}; targeted repairs: {quality['targeted_local_repair_count']}",
        f"Usage: input {quality['input_tokens_reported']} (unknown attempts {quality['input_tokens_unknown_attempts']}), output {quality['output_tokens_reported']} (unknown attempts {quality['output_tokens_unknown_attempts']}), elapsed {quality['elapsed_seconds_total']} seconds, monetary cost unknown.",
        f"Manual source review: {quality['manual_source_review_status']} ({quality['manual_source_review_count']} items; {quality['manual_source_review_rule']}).",
        "Clinical status: NOT_CLINICALLY_VALIDATED. No clinical label was automatically confirmed.",
        "",
        "## Indicator rows",
        "",
        "| ID | Metric | Category | n | N | Unknown | Not applicable | Unit |",
        "|---|---|---|---:|---:|---:|---:|---|",
    ]
    for row in rows:
        lines.append(f"| {row['study_id']} | {row['metric']} | {row['category']} | {row['numerator_n']} | {row['denominator_N']} | {row['unknown_n']} | {row['not_applicable_n']} | {row['unit']} |")
    lines.extend(["", "All rows remain descriptive. No treatment correctness, efficacy, survival, or causal conclusion is evaluated.", ""])
    path.write_text("\n".join(lines), encoding="utf-8")
    path.chmod(0o600)


def _public_markdown(rows: list[dict[str, Any]], quality: dict[str, Any], scope: str) -> str:
    lines = [
        "# Experiment 1 feasibility report",
        "",
        "Frozen design v0.1.0. This report summarizes only de-identified cohort aggregates.",
        "",
        f"Analysis scope: {scope}.",
        f"Selected source cases: {quality['selected_case_count']}; completed extraction: {quality['completed_case_count']}; failed, partial, or not run: {quality['failed_or_partial_case_count']}.",
        f"S10 technical checks found {quality['schema_date_case_id_or_provenance_issue_count']} schema, date, case ID, or source-link issues across completed cases.",
        f"Exact source quote entries: {quality['valid_source_quote_entries']}/{quality['provenance_entries']}.",
        f"Provider attempts: {quality['provider_attempt_count']}; failed attempts: {quality['provider_failed_attempt_count']}; local repair attempts: {quality['targeted_local_repair_count']}.",
        f"Provider usage reports {quality['input_tokens_reported']} input tokens and {quality['output_tokens_reported']} output tokens. Unknown usage counts are {quality['input_tokens_unknown_attempts']} input and {quality['output_tokens_unknown_attempts']} output attempts. Monetary cost is unknown.",
        f"Codex source review covered {quality['codex_backchecked_record_count']}/{quality['manual_source_review_count']} sampled records.",
        f"Clinical review remains {quality['clinical_validation_status']}.",
        "",
        "No clinical label was automatically confirmed. The extraction does not establish treatment appropriateness, true efficacy, survival, or causal effects.",
        "",
        "## S01–S10 aggregates",
        "",
        "| ID | Metric | Category | n | N | Unknown | Not applicable | Unit | Assessable rate | All-cohort rate |",
        "|---|---|---|---:|---:|---:|---:|---|---:|---:|",
    ]
    for row in rows:
        rate = "" if row["rate_assessable"] is None else f"{row['rate_assessable']:.3f}"
        all_rate = "" if row["rate_all_cohort"] is None else f"{row['rate_all_cohort']:.3f}"
        category = row["category"].replace("|", r"\|")
        values = (row["study_id"], row["metric"], category, row["numerator_n"],
                  row["denominator_N"], row["unknown_n"], row["not_applicable_n"], row["unit"], rate, all_rate)
        lines.append("| " + " | ".join("" if value is None else str(value) for value in values) + " |")
    lines.extend(["", "The aggregate CSV identifies each row's denominator and unit. Confidence intervals use case-level bootstrap.", ""])
    return "\n".join(lines)


def analyze_run(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    if args.scope not in {"smoke", "pilot", "cohort"}:
        raise ValueError("scope must be smoke, pilot, or cohort")
    with pipeline.run_lock(run_dir):
        return _analyze_locked(args, run_dir)


def _analyze_locked(args: argparse.Namespace, run_dir: Path) -> int:
    cases, extractions, scope_info = _case_data(run_dir, args.scope)
    _write_flat_tables(run_dir, args.scope, cases, extractions, _record_rows(extractions, cases))
    flat = _record_rows(_completed(extractions, cases), cases)
    rows: list[dict[str, Any]] = []
    linkages: list[dict[str, Any]] = []
    if args.scope != "smoke":
        _summarize_s01_s03(rows, cases, extractions, flat)
        _summarize_s04(rows, cases, extractions, flat, linkages)
        _summarize_s05_s06(rows, cases, extractions, flat, linkages)
        _summarize_s07(rows, cases, extractions, flat)
        _summarize_s08(rows, cases, extractions, flat)
        _summarize_s09(rows, cases, extractions, flat, linkages)
        pipeline.atomic_write_json(run_dir / "analysis_private" / args.scope / "episode_linkage.private.json", linkages)
    quality = _s10_quality(run_dir, args.scope, rows, cases, extractions, flat, scope_info)
    for row in rows:
        row["source_frame_N"] = scope_info["queue"].get("population_case_count")
    analysis_dir = run_dir / "analysis_private" / args.scope
    _write_csv(analysis_dir / "aggregates.private.csv", rows)
    _write_private_report(run_dir, args.scope, rows, quality, cases)
    if args.public_dir:
        public_dir = Path(args.public_dir).resolve()
        if public_dir == run_dir or run_dir in public_dir.parents:
            raise ValueError("the public aggregate directory must be separate from the private run directory")
        public_dir.mkdir(parents=True, exist_ok=True)
        aggregate_path = public_dir / "experiment1_aggregates.csv"
        _write_csv(aggregate_path, rows)
        report = _public_markdown(rows, quality, args.scope)
        report_path = public_dir / "feasibility_report.md"
        report_path.write_text(report, encoding="utf-8")
        report_path.chmod(0o644)
        aggregate_path.chmod(0o644)
    print(json.dumps({"scope": args.scope, "selected_cases": len(cases),
                      "completed_extractions": quality["completed_case_count"],
                      "technical_issue_count": quality["schema_date_case_id_or_provenance_issue_count"],
                      "source_quote_entries": quality["provenance_entries"],
                      "valid_source_quote_entries": quality["valid_source_quote_entries"],
                      "exact_source_offset_occurrences": quality["exact_source_offset_occurrences"],
                      "manual_review_status": quality["manual_source_review_status"],
                      "technical_gate_pass": quality.get("pass")}, ensure_ascii=False))
    if args.scope == "smoke":
        return 0 if quality.get("pass") else 2
    return 0
