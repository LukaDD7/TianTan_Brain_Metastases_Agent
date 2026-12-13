"""Isolated factual extraction pipeline for TTBM Experiment 1 v0.1.0."""
from __future__ import annotations

import argparse
import calendar
import copy
import fcntl
import hashlib
import json
import os
import random
import re
import stat
import sys
import time
import unicodedata
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = Path(__file__).resolve().parent
SCHEMA_PATH = PACKAGE / "clinical_extraction.schema.json"
PROTOCOL_PATH = PACKAGE / "PROTOCOL_CN.md"
PROMPT_PATH = PACKAGE / "prompts" / "extraction.md"
MODEL_ID = "deepseek-v4-pro"
AUTHORIZED_HOST = "apicz.boyuerichdata.com"
DISPATCH_POLICY = "hospital_approved_nonidentifying_sources_v1"
MAX_CASE_REQUESTS = 8
IDENTIFIER_NUMBER = re.compile(
    r"(?im)(?<![a-z_])(?:住院号|病案号|病历号|门诊号|身份证(?:号码|号)?|"
    r"手机号|联系电话|电话(?:号码)?|patient_id|mrn)(?![a-z_])\**\s*:?\s*"
    r"\+?(?=[a-z0-9-]*[0-9])[a-z0-9][a-z0-9-]{3,}(?![a-z0-9-])"
)
IDENTIFIER_NAME = re.compile(
    r"(?im)(?<![a-z_])(?:姓名|patient[ _]+name)(?![a-z_])\**[^\S\r\n]*"
    r"(?:[:][^\S\r\n]*|\r?\n[^\S\r\n]*)([^\r\n|;；]+)"
)
REDACTED_NAME = re.compile(r"(?:redacted|已脱敏|已隐去|未知|未提供|无|[-*—×]+)", re.IGNORECASE)
DATASET_DIRS = {
    "Set-1": Path("patient_input/Set-1_field_packets"),
    "Set-2": Path("patient_input/Set-2_field_packets"),
}
ARRAY_FIELDS = (
    "demographics", "cancers", "biomarkers", "disease_sites", "treatments", "assessments",
    "clinical_statuses", "documented_decisions", "followups", "conflicts",
)
SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA)
PROMPT_TEMPLATE = PROMPT_PATH.read_text(encoding="utf-8").strip()


@dataclass(frozen=True)
class SourceParagraph:
    source_id: str
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class CaseSource:
    case_id: str
    dataset: str
    patient_id: str | None
    source_file: str
    source_sha256: str
    text: str
    paragraphs: tuple[SourceParagraph, ...]
    source_kind: str = "field_packet"

    def provider_input(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "source_paragraphs": [
                {"source_id": paragraph.source_id, "text": paragraph.text}
                for paragraph in self.paragraphs
            ],
        }

    def private_manifest_row(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "dataset": self.dataset,
            "source_mapping_key": self.patient_id,
            "source_file": self.source_file,
            "source_kind": self.source_kind,
            "input_sha256": self.source_sha256,
            "source_characters": len(self.text),
            "paragraph_count": len(self.paragraphs),
            "source_snapshot_sha256": source_snapshot_sha256(self.paragraphs),
        }


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def source_snapshot_sha256(paragraphs: tuple[SourceParagraph, ...]) -> str:
    return sha256_bytes(canonical_json([asdict(paragraph) for paragraph in paragraphs]).encode("utf-8"))


def atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    temporary = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                   "w", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(path)
    path.chmod(0o600)


def paragraph_spans(text: str) -> tuple[SourceParagraph, ...]:
    """Group the existing MDT source spans at blank lines without rewriting text."""
    from mdt_v10.pipeline import parse_source_spans

    if not text.strip():
        return ()
    groups: list[tuple[int, int]] = []
    for span in parse_source_spans(text):
        if groups and text[groups[-1][1]:span.start] in {"\n", "\r", "\r\n"}:
            groups[-1] = (groups[-1][0], span.end)
        else:
            groups.append((span.start, span.end))
    return tuple(SourceParagraph(f"P{index:04d}", text[start:end], start, end)
                 for index, (start, end) in enumerate(groups, 1))


def clinical_paragraphs(text: str) -> tuple[SourceParagraph, ...]:
    marker = re.search(r"(?m)^## Original Clinical Source Fields[^\S\n]*\n", text)
    if marker is None:
        return paragraph_spans(text)
    offset = marker.end()
    return tuple(replace(row, start=row.start + offset, end=row.end + offset)
                 for row in paragraph_spans(text[offset:]))


def load_field_packet_cases(root: Path = ROOT) -> list[CaseSource]:
    cases: list[CaseSource] = []
    for dataset, relative_dir in DATASET_DIRS.items():
        directory = root / relative_dir
        manifest_path = directory / "source_packet_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("case_mode") != "independent_single_visit":
            raise ValueError(f"{dataset} manifest does not declare independent single visits")
        summaries = manifest.get("summaries")
        if not isinstance(summaries, list) or len(summaries) != manifest.get("case_count"):
            raise ValueError(f"{dataset} source manifest count does not match its case rows")
        for row in summaries:
            source_path = root / row["output_file"]
            if not source_path.is_file() or source_path.resolve().parent != directory.resolve():
                raise ValueError(f"{dataset} source path is missing or outside its field packet directory")
            raw = source_path.read_bytes()
            text = raw.decode("utf-8")
            if not text:
                raise ValueError(f"{dataset} contains an empty source packet")
            source_case_id = row.get("source_case_id")
            if not isinstance(source_case_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", source_case_id):
                raise ValueError(f"{dataset} source manifest contains an invalid case ID")
            case_name = f"{dataset.replace('-', '').upper()}_{source_case_id}"
            cases.append(CaseSource(
                case_id=case_name,
                dataset=dataset,
                patient_id=str(row["patient_id"]) if row.get("patient_id") is not None else None,
                source_file=str(source_path.relative_to(root)),
                source_sha256=sha256_bytes(raw),
                text=text,
                paragraphs=clinical_paragraphs(text),
            ))
    case_ids = [case.case_id for case in cases]
    if len(case_ids) != len(set(case_ids)):
        raise ValueError("source manifests contain duplicate case IDs")
    return sorted(cases, key=lambda case: case.case_id)


def _archive_sources(archive_paths: list[Path]) -> tuple[list[CaseSource], dict[str, int]]:
    """Load unique archived patient source snapshots without reading Agent output."""
    by_input_hash: dict[str, CaseSource] = {}
    conflicted_hashes: set[str] = set()
    counts = Counter()
    for archive_path in sorted(archive_paths):
        try:
            with ZipFile(archive_path) as archive:
                names = archive.namelist()
                patient_names = [name for name in names if name.endswith("sources/patient.json")]
                execution_names = [name for name in names if name.endswith("execution.json")]
                counts["archives_with_patient_sources"] += bool(patient_names)
                counts["patient_source_entries"] += len(patient_names)
                counts["execution_entries"] += len(execution_names)
                for patient_name in patient_names:
                    parent = patient_name.rsplit("/", 2)[0]
                    related_executions = [name for name in execution_names
                                          if name.startswith(parent + "/")]
                    input_hashes = set()
                    source_snapshot_hashes = set()
                    for execution_name in related_executions:
                        try:
                            execution = json.loads(archive.read(execution_name))
                        except (KeyError, json.JSONDecodeError):
                            continue
                        input_hash = execution.get("input_sha256")
                        snapshot = execution.get("source_snapshot")
                        if isinstance(snapshot, dict) and isinstance(snapshot.get("sources/patient.json"), str):
                            source_snapshot_hashes.add(snapshot["sources/patient.json"])
                        if isinstance(input_hash, str) and re.fullmatch(r"[0-9a-f]{64}", input_hash):
                            input_hashes.add(input_hash)
                    if len(input_hashes) != 1:
                        counts["source_entries_without_unique_input_hash"] += 1
                        continue
                    input_hash = next(iter(input_hashes))
                    if input_hash in conflicted_hashes:
                        counts["source_entries_for_conflicted_input"] += 1
                        continue
                    try:
                        source_rows = json.loads(archive.read(patient_name))
                    except (KeyError, json.JSONDecodeError):
                        counts["malformed_patient_sources"] += 1
                        continue
                    if source_snapshot_hashes and source_snapshot_hashes != {
                        sha256_bytes(canonical_json(source_rows).encode("utf-8"))
                    }:
                        counts["source_snapshot_hash_mismatches"] += 1
                        continue
                    if not isinstance(source_rows, list) or not source_rows:
                        counts["malformed_patient_sources"] += 1
                        continue
                    paragraphs: list[SourceParagraph] = []
                    for row in source_rows:
                        if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                                or not isinstance(row.get("text"), str)
                                or not row["text"]
                                or type(row.get("start")) is not int or type(row.get("end")) is not int
                                or row["start"] < 0
                                or row["end"] != row["start"] + len(row["text"])):
                            paragraphs = []
                            break
                        paragraphs.append(SourceParagraph(row["id"], row["text"], row["start"], row["end"]))
                    if (not paragraphs or len({row.source_id for row in paragraphs}) != len(paragraphs)
                            or any(left.end > right.start for left, right in zip(paragraphs, paragraphs[1:]))):
                        counts["malformed_patient_sources"] += 1
                        continue
                    case_id = f"ARCHIVE_{input_hash[:16]}"
                    combined_text = "\n".join(row.text for row in paragraphs)
                    candidate = CaseSource(
                        case_id=case_id,
                        dataset="archived_run_source",
                        patient_id=None,
                        source_file=f"{archive_path}:{patient_name}",
                        source_sha256=input_hash,
                        text=combined_text,
                        paragraphs=tuple(paragraphs),
                        source_kind="archived_patient_source",
                    )
                    previous = by_input_hash.get(input_hash)
                    if previous is not None and previous.paragraphs != candidate.paragraphs:
                        counts["conflicting_duplicate_inputs"] += 1
                        del by_input_hash[input_hash]
                        conflicted_hashes.add(input_hash)
                        continue
                    if previous is not None:
                        counts["duplicate_source_entries"] += 1
                    else:
                        by_input_hash[input_hash] = candidate
        except (OSError, BadZipFile, KeyError, json.JSONDecodeError):
            counts["unreadable_archives"] += 1
            continue
    counts["distinct_source_inputs"] = len(by_input_hash)
    counts["duplicate_source_entries"] += 0
    return sorted(by_input_hash.values(), key=lambda case: case.case_id), dict(counts)


def load_archive_zip(archive_path: Path) -> list[CaseSource]:
    cases, _ = _archive_sources([archive_path])
    return cases


def reproducible_sample(cases: list[CaseSource], count: int, seed: int) -> list[CaseSource]:
    if count < 1 or count > len(cases):
        raise ValueError(f"sample size must be between 1 and {len(cases)}")
    return random.Random(seed).sample(sorted(cases, key=lambda case: case.case_id), count)


def _inline_ref(reference: str, root: dict[str, Any], stack: tuple[str, ...]) -> dict[str, Any]:
    if not reference.startswith("#/$defs/"):
        raise ValueError(f"unsupported schema reference {reference}")
    if reference in stack:
        raise ValueError(f"recursive schema reference {reference}")
    target: Any = root
    for part in reference[2:].split("/"):
        target = target[part.replace("~1", "/").replace("~0", "~")]
    if not isinstance(target, dict):
        raise ValueError(f"schema reference {reference} does not target an object")
    return project_schema_node(target, root, (*stack, reference))


def project_schema_node(node: Any, root: dict[str, Any], stack: tuple[str, ...] = ()) -> Any:
    """Inline local refs and express nullable types without changing constraints."""
    if isinstance(node, list):
        return [project_schema_node(item, root, stack) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        resolved = _inline_ref(node["$ref"], root, stack)
        siblings = {key: value for key, value in node.items() if key != "$ref"}
        if siblings:
            resolved.update(project_schema_node(siblings, root, stack))
        return resolved
    if "anyOf" in node:
        branches = node["anyOf"]
        null_branches = [branch for branch in branches if branch.get("type") == "null"]
        value_branches = [branch for branch in branches if branch.get("type") != "null"]
        if len(null_branches) != 1 or len(value_branches) != 1:
            raise ValueError("wire projection supports only one nullable value branch")
        projected = project_schema_node(value_branches[0], root, stack)
        value_type = projected.get("type")
        if not isinstance(value_type, str):
            raise ValueError("nullable schema branch must have one primitive type")
        projected["type"] = [value_type, "null"]
        return projected
    result: dict[str, Any] = {}
    for key, value in node.items():
        if key in {"$schema", "$defs", "$id", "title", "default", "examples"}:
            continue
        result[key] = project_schema_node(value, root, stack)
    return result


def provider_wire_schema() -> dict[str, Any]:
    projection = project_schema_node(SCHEMA, SCHEMA)
    if "$ref" in canonical_json(projection) or "anyOf" in canonical_json(projection) or "$defs" in projection:
        raise ValueError("wire schema still contains unsupported standard JSON Schema features")
    return projection


def json_no_duplicate_keys(value: str) -> Any:
    def unique_object(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("duplicate JSON object key")
            result[key] = item
        return result
    return json.loads(value, object_pairs_hook=unique_object, parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite JSON number")))


def _date_range(date_object: dict[str, Any]) -> tuple[date, date] | None:
    value = date_object.get("value")
    precision = date_object.get("precision")
    if not isinstance(value, str):
        return None
    if precision == "year" and re.fullmatch(r"\d{4}", value):
        return date(int(value), 1, 1), date(int(value), 12, 31)
    if precision == "month" and re.fullmatch(r"\d{4}-\d{2}", value):
        year, month = map(int, value.split("-"))
        first = date(year, month, 1)
        return first, date(year, month, calendar.monthrange(year, month)[1])
    if precision == "day" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        parsed = date.fromisoformat(value)
        return parsed, parsed
    return None


def validate_date_precision(value: Any, path: str = "", issues: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    if issues is None:
        issues = []
    if isinstance(value, dict):
        if set(("value", "precision", "raw")).issubset(value):
            event_value = value.get("value")
            precision = value.get("precision")
            valid = ((precision == "day" and isinstance(event_value, str) and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", event_value)))
                     or (precision == "month" and isinstance(event_value, str) and bool(re.fullmatch(r"\d{4}-\d{2}", event_value)))
                     or (precision == "year" and isinstance(event_value, str) and bool(re.fullmatch(r"\d{4}", event_value)))
                     or (precision in ("relative", "unknown") and event_value is None))
            if valid and event_value is not None:
                try:
                    _date_range(value)
                except (ValueError, TypeError, OverflowError):
                    valid = False
            if not valid:
                issues.append({"path": f"{path}/value", "message": "date value and precision do not form a valid calendar date"})
        for key, item in value.items():
            validate_date_precision(item, f"{path}/{_escape_pointer(key)}", issues)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            validate_date_precision(item, f"{path}/{index}", issues)
    return issues


def _escape_pointer(part: str) -> str:
    return part.replace("~", "~0").replace("/", "~1")


def validate_provenance(candidate: dict[str, Any], source: CaseSource) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    allowed_ids = {paragraph.source_id for paragraph in source.paragraphs}
    issues: list[dict[str, Any]] = []
    offsets: list[dict[str, Any]] = []
    for field in ARRAY_FIELDS:
        rows = candidate.get(field, [])
        if not isinstance(rows, list):
            continue
        for row_index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            provenance = row.get("provenance", [])
            for prov_index, item in enumerate(provenance if isinstance(provenance, list) else []):
                if not isinstance(item, dict):
                    continue
                path = f"/{field}/{row_index}/provenance/{prov_index}"
                source_ids = item.get("source_ids")
                quote = item.get("quote")
                if (not isinstance(source_ids, list) or not source_ids
                        or any(not isinstance(source_id, str) or source_id not in allowed_ids
                               for source_id in source_ids)):
                    issues.append({"path": f"{path}/source_ids", "message": "source_ids must reference only paragraphs supplied for this request"})
                    continue
                matching = [paragraph for paragraph in source.paragraphs
                            if paragraph.source_id in source_ids and isinstance(quote, str)
                            and quote.strip() and quote in paragraph.text]
                if not matching:
                    issues.append({"path": f"{path}/quote", "message": "quote is not an exact continuous substring of a cited source paragraph"})
                    continue
                for paragraph in matching:
                    search_from = 0
                    while True:
                        local_offset = paragraph.text.find(quote, search_from)
                        if local_offset < 0:
                            break
                        offsets.append({
                            "record_field": field,
                            "record_index": row_index,
                            "provenance_index": prov_index,
                            "source_id": paragraph.source_id,
                            "start": paragraph.start + local_offset,
                            "end": paragraph.start + local_offset + len(quote),
                        })
                        search_from = local_offset + 1
    return issues, offsets


def validate_extraction(candidate: Any, source: CaseSource) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    issues = []
    for error in sorted(VALIDATOR.iter_errors(candidate), key=lambda item: list(map(str, item.absolute_path))):
        pointer = "/" + "/".join(_escape_pointer(str(part)) for part in error.absolute_path)
        if error.validator == "required" and isinstance(error.instance, dict):
            for name in error.validator_value:
                if name not in error.instance:
                    issues.append({"path": f"{pointer.rstrip('/')}/{_escape_pointer(name)}",
                                   "message": "missing required property"})
        elif error.validator == "additionalProperties" and isinstance(error.instance, dict):
            for name in sorted(set(error.instance) - set(error.schema["properties"])):
                issues.append({"path": f"{pointer.rstrip('/')}/{_escape_pointer(name)}",
                               "message": "unexpected property"})
        else:
            issues.append({"path": pointer, "message": error.message})
    if not isinstance(candidate, dict):
        return issues, []
    if candidate.get("case_id") != source.case_id:
        issues.append({"path": "/case_id", "message": "case_id must equal the request case_id"})
    issues.extend(validate_date_precision(candidate))
    provenance_issues, offsets = validate_provenance(candidate, source)
    issues.extend(provenance_issues)
    return deduplicate_issue_paths(issues), offsets


def deduplicate_issue_paths(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for issue in issues:
        unique[(issue["path"], issue["message"])] = issue
    return list(unique.values())


def _pointer_tokens(pointer: str) -> list[str]:
    if not pointer.startswith("/"):
        raise ValueError("repair path must be a JSON pointer")
    return [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]


def apply_local_edits(candidate: dict[str, Any], edits: list[dict[str, Any]], allowed_paths: set[str]) -> dict[str, Any]:
    result = copy.deepcopy(candidate)
    seen: set[str] = set()
    normalized_edits = []
    for edit in edits:
        if not isinstance(edit, dict) or edit.get("path") not in allowed_paths:
            raise ValueError("repair attempted to change a path outside the validator findings")
        pointer = edit["path"]
        if pointer in seen:
            raise ValueError("repair contains duplicate target paths")
        seen.add(pointer)
        normalized_edits.append(edit)
    normalized_edits.sort(key=lambda edit: _repair_order(edit))
    for edit in normalized_edits:
        pointer = edit["path"]
        tokens = _pointer_tokens(pointer)
        if not tokens:
            raise ValueError("root object replacement is not allowed during local repair")
        parent: Any = result
        for token in tokens[:-1]:
            parent = parent[int(token)] if isinstance(parent, list) else parent[token]
        key = tokens[-1]
        operation = edit.get("operation", "set")
        if operation == "remove":
            if isinstance(parent, list):
                parent.pop(int(key))
            else:
                parent.pop(key, None)
        elif operation == "set":
            if isinstance(parent, list):
                parent[int(key)] = edit.get("value")
            else:
                parent[key] = edit.get("value")
        else:
            raise ValueError("repair operation must be set or remove")
    return result


def _repair_order(edit: dict[str, Any]) -> tuple[int, str, int]:
    """Apply ordinary edits first, then remove array elements from highest index down."""
    tokens = _pointer_tokens(edit["path"])
    is_array_item_removal = edit.get("operation") == "remove" and tokens and tokens[-1].isdigit()
    parent = "/".join(tokens[:-1])
    index = int(tokens[-1]) if is_array_item_removal else 0
    return (1 if is_array_item_removal else 0, parent, -index)


def targeted_issue_paths(issues: list[dict[str, Any]]) -> set[str]:
    paths: set[str] = set()
    for issue in issues:
        path = issue["path"]
        if path == "/" or not path.startswith("/"):
            continue
        if issue["message"] == "date value and precision do not form a valid calendar date" and "/" in path[1:]:
            paths.add(path.rsplit("/", 1)[0])
        else:
            paths.add(path)
        if "/provenance/" in path and path.endswith(("/quote", "/source_ids")):
            parent = path.rsplit("/", 1)[0]
            paths.update({f"{parent}/quote", f"{parent}/source_ids"})
    return {path for path in paths if not any(path.startswith(parent + "/") for parent in paths)}


def repair_schema(paths: set[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "edits": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "enum": sorted(paths)},
                        "operation": {"type": "string", "enum": ["set", "remove"]},
                        "value": {},
                    },
                    "required": ["path", "operation"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["edits"],
        "additionalProperties": False,
    }


def private_prompt(source: CaseSource) -> str:
    return PROMPT_TEMPLATE + "\n\nINPUT JSON\n" + json.dumps(source.provider_input(), ensure_ascii=False, separators=(",", ":"))


def repair_prompt(source: CaseSource, candidate: dict[str, Any], issues: list[dict[str, Any]], paths: set[str]) -> str:
    current_values: dict[str, Any] = {}
    for pointer in sorted(paths):
        try:
            value: Any = candidate
            for token in _pointer_tokens(pointer):
                value = value[int(token)] if isinstance(value, list) else value[token]
            current_values[pointer] = value
        except (KeyError, IndexError, ValueError, TypeError):
            current_values[pointer] = {"missing": True}
    data = source.provider_input()
    return (
        "Repair only the listed JSON pointer paths using only the supplied case_id and source paragraphs. "
        "Do not make clinical judgments or change any other field. Return one call to RepairEdits. "
        "For each provenance quote, copy a short continuous substring exactly character by character from a source paragraph. "
        "Set the related source_ids path to include the paragraph ID that contains that exact quote. "
        "Do not paraphrase, normalize whitespace, omit punctuation inside the quote, or invent source IDs. "
        "When fixing a date object, set value, precision and raw together. Do not resolve relative dates to a calendar date "
        "or use a neighboring event's date. For a missing property use operation set. "
        "For an unsupported extra property use operation remove. "
        "The runtime will merge these edits into the preserved candidate and validate the entire fixed schema.\n\n"
        f"Allowed paths: {json.dumps(sorted(paths), ensure_ascii=False)}\n"
        f"Validation findings: {json.dumps(issues, ensure_ascii=False)}\n"
        f"Current values at allowed paths: {json.dumps(current_values, ensure_ascii=False)}\n"
        f"INPUT JSON\n{json.dumps(data, ensure_ascii=False, separators=(',', ':'))}"
    )


def _ensure_private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise PermissionError("research run directory must be private to the current user")


def has_direct_identifier(text: str) -> bool:
    normalized = unicodedata.normalize("NFKC", text)
    if IDENTIFIER_NUMBER.search(normalized):
        return True
    for match in IDENTIFIER_NAME.finditer(normalized):
        value = match[1].strip().strip("[]【】").strip()
        if value and not value.startswith("#") and not REDACTED_NAME.fullmatch(value):
            return True
    return False


def require_dispatchable_sources(cases: list[CaseSource]) -> None:
    blocked = sum(
        has_direct_identifier(source.text)
        or has_direct_identifier("\n".join(paragraph.text for paragraph in source.paragraphs))
        for source in cases
    )
    if blocked:
        raise ValueError(f"{blocked} selected sources contain direct identifier fields. Use hospital-approved de-identified sources.")


@contextmanager
def run_lock(run_dir: Path):
    _ensure_private_directory(run_dir)
    with (run_dir / ".experiment1.lock").open("a") as stream:
        os.fchmod(stream.fileno(), 0o600)
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _write_receipt(run_dir: Path, case_id: str, attempt: int, request_body: dict[str, Any] | None,
                   response: Any, request_kind: str, elapsed_seconds: float, status: str,
                   input_tokens: int | None, output_tokens: int | None, model_name: str | None,
                   error_type: str | None = None, outcome_unknown: bool = False,
                   duplicate_possible: bool = False, chunk_index: int | None = None,
                   reasoning_tokens: int | None = None, text_tokens: int | None = None,
                   provider_status_code: int | None = None) -> None:
    directory = run_dir / "cases" / case_id / "receipts"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    receipt = {
        "case_id": case_id,
        "attempt": attempt,
        "request_kind": request_kind,
        "chunk_index": chunk_index,
        "requested_model_id": MODEL_ID,
        "returned_model_id": model_name,
        "request_sha256": sha256_bytes(canonical_json(request_body).encode()) if request_body else None,
        "request_body": request_body,
        "provider_response": response,
        "status": status,
        "error_type": error_type,
        "provider_status_code": provider_status_code,
        "outcome_unknown": outcome_unknown,
        "duplicate_possible": duplicate_possible,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "reasoning_tokens": reasoning_tokens,
        "text_tokens": text_tokens,
        "elapsed_seconds": round(elapsed_seconds, 6),
        "recorded_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    atomic_write_json(directory / f"attempt_{attempt:02d}.json", receipt)


def _decode_provider_value(value: Any) -> Any:
    if isinstance(value, str):
        return json_no_duplicate_keys(value)
    return value


def _make_wire_model(schema: dict[str, Any], name: str = "ClinicalExtractionV010"):
    from pydantic import BaseModel, ConfigDict

    class ExtractionWire(BaseModel):
        model_config = ConfigDict(extra="forbid")

        @classmethod
        def model_json_schema(cls, *args, **kwargs):
            return copy.deepcopy(schema)

    ExtractionWire.__name__ = name
    return ExtractionWire


def _provider(model_id: str = MODEL_ID, reasoning_effort: str = "high",
              max_output_tokens: int = 24_000, wire_schema: dict[str, Any] | None = None):
    from mdt_v10.boyue import BoyueProvider
    from mdt_v10.models import RunConfig

    class SchemaBoyue(BoyueProvider):
        def __init__(self, config, schema):
            self.wire_schema = schema
            super().__init__(config)
            self.last_body = None

        def _parameters(self, response_model):
            return copy.deepcopy(self.wire_schema)

        def _body(self, response_model, prompt):
            body = super()._body(response_model, prompt)
            self.last_body = copy.deepcopy(body)
            return body

    config = RunConfig(
        model_name=model_id,
        reasoning_effort=reasoning_effort,
        temperature=0.0,
        max_output_tokens=max_output_tokens,
        context_window_tokens=131_072,
        max_request_input_tokens=100_000,
        request_timeout_seconds=480.0,
        wall_time_seconds=600.0,
        finalize_reserve_seconds=0.0,
        max_model_requests=MAX_CASE_REQUESTS,
        max_tool_calls=0,
        max_input_tokens=250_000,
        external_tools=[],
    )
    provider = SchemaBoyue(config, copy.deepcopy(wire_schema) if wire_schema is not None else provider_wire_schema())
    provider.validate_configuration()
    endpoint = urlsplit(provider.url)
    if endpoint.hostname != AUTHORIZED_HOST or endpoint.port not in (None, 443):
        raise ValueError("configured Provider host does not match the verified experiment endpoint")
    if provider.config.model_name != MODEL_ID:
        raise ValueError("model ID must remain the exact verified deepseek-v4-pro ID")
    if reasoning_effort != "high":
        raise ValueError("Experiment 1 requires the configured thinking effort")
    return provider


def _case_status_path(run_dir: Path, case_id: str) -> Path:
    return run_dir / "cases" / case_id / "case_status.json"


def _run_one_call(provider, response_model, prompt: str, stage: str) -> tuple[Any, dict[str, Any], float, str | None]:
    provider.last_body = None
    reply = None
    response_count = len(provider.responses)
    started = time.monotonic()
    try:
        reply = provider.complete(stage=stage, response_model=response_model, prompt=prompt, timeout_seconds=480.0)
        value = _decode_provider_value(reply.value) if reply.value is not None else None
        error_type = None
        status_code = None
    except (Exception, KeyboardInterrupt) as exc:
        value = None
        error_type = type(exc).__name__
        status_code = getattr(exc, "status_code", None)
    response = provider.responses[-1].get("response") if len(provider.responses) > response_count else None
    result = {"reply": reply, "value": value, "response": response, "status_code": status_code}
    return result, provider.last_body, time.monotonic() - started, error_type


def _record_reply(run_dir: Path, source: CaseSource, attempt: int, request_kind: str,
                  result: dict[str, Any], request_body: dict[str, Any] | None,
                  elapsed: float, error_type: str | None = None,
                  chunk_index: int | None = None) -> dict[str, Any]:
    reply = result.get("reply")
    usage = getattr(reply, "usage", None) if reply is not None else None
    model_name = getattr(reply, "model_name", None) if reply is not None else None
    response = result.get("response")
    choices = response.get("choices", []) if isinstance(response, dict) else []
    first_choice = choices[0] if choices and isinstance(choices[0], dict) else {}
    status = "completed" if reply is not None and response is not None else "failed"
    if not model_name and isinstance(response, dict):
        model_name = response.get("model")
    if response is not None and model_name != MODEL_ID:
        status = "model_mismatch"
    if error_type == "KeyboardInterrupt":
        status = "interrupted_by_operator"
    row = {
        "attempt": attempt,
        "request_kind": request_kind,
        "chunk_index": chunk_index,
        "status": status,
        "requested_model_id": MODEL_ID,
        "returned_model_id": model_name,
        "provider_response_id": response.get("id") if isinstance(response, dict) else None,
        "finish_reason": first_choice.get("finish_reason"),
        "input_tokens": usage.input_tokens if usage is not None else None,
        "output_tokens": usage.output_tokens if usage is not None else None,
        "reasoning_tokens": usage.reasoning_tokens if usage is not None else None,
        "text_tokens": usage.text_tokens if usage is not None else None,
        "elapsed_seconds": round(elapsed, 6),
        "error_type": error_type,
        "provider_status_code": result.get("status_code"),
        "outcome_unknown": bool(error_type and request_body and response is None and result.get("status_code") is None),
    }
    row["duplicate_possible"] = row["outcome_unknown"]
    _write_receipt(run_dir, source.case_id, attempt, request_body, response, request_kind,
                   elapsed, status, row["input_tokens"], row["output_tokens"], model_name,
                   error_type=error_type, outcome_unknown=row["outcome_unknown"],
                   duplicate_possible=row["duplicate_possible"], chunk_index=chunk_index,
                   reasoning_tokens=row["reasoning_tokens"], text_tokens=row["text_tokens"],
                   provider_status_code=row["provider_status_code"])
    return row


def _targeted_repair(source: CaseSource, run_dir: Path, provider, candidate: dict[str, Any],
                     issues: list[dict[str, Any]], offsets: list[dict[str, Any]], *,
                     first_attempt: int, max_requests: int,
                     chunk_index: int | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    require_dispatchable_sources([source])
    allowed_paths = targeted_issue_paths(issues)
    if not allowed_paths or max_requests < 1:
        return candidate, {"status": "repair_not_attempted", "attempts": [],
                           "issues": issues, "source_offsets": offsets}
    repair_wire_schema = repair_schema(allowed_paths)
    repair_model = _make_wire_model(repair_wire_schema, "RepairEdits")
    provider.wire_schema = copy.deepcopy(repair_wire_schema)
    prompt = repair_prompt(source, candidate, issues, allowed_paths)
    if provider.estimate_input_tokens(response_model=repair_model, prompt=prompt) > provider.config.max_request_input_tokens:
        return candidate, {"status": "repair_input_too_long", "attempts": [],
                           "issues": issues, "source_offsets": offsets}
    repair_result, repair_body, repair_elapsed, repair_error = _run_one_call(
        provider, repair_model, prompt, "experiment1_targeted_local_repair")
    repair_row = _record_reply(run_dir, source, first_attempt, "targeted_local_repair", repair_result,
                               repair_body, repair_elapsed, repair_error, chunk_index)
    repair_value = repair_result.get("value")
    if repair_error or repair_row["status"] != "completed" or not isinstance(repair_value, dict):
        return candidate, {"status": "repair_failed", "attempts": [repair_row],
                           "issues": issues, "source_offsets": offsets}
    schema_errors = list(Draft202012Validator(repair_wire_schema).iter_errors(repair_value))
    if schema_errors:
        return candidate, {"status": "repair_invalid", "attempts": [repair_row],
                           "issues": [*issues, {"path": "/repair", "message": "repair edits do not match the targeted repair schema"}],
                           "source_offsets": offsets}
    try:
        repaired = apply_local_edits(candidate, repair_value.get("edits", []), allowed_paths)
        remaining_issues, repaired_offsets = validate_extraction(repaired, source)
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        return candidate, {"status": "repair_merge_failed", "attempts": [repair_row],
                           "issues": [*issues, {"path": "/repair", "message": f"local repair could not be applied: {type(exc).__name__}"}],
                           "source_offsets": offsets}
    return repaired, {"status": "completed" if not remaining_issues else "validation_failed",
                      "attempts": [repair_row], "issues": remaining_issues,
                      "source_offsets": repaired_offsets}


def _request_with_repair(source: CaseSource, run_dir: Path, *, allow_repair: bool,
                         first_attempt: int = 1, max_requests: int = MAX_CASE_REQUESTS,
                         chunk_index: int | None = None,
                         max_output_tokens: int = 24_000) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    require_dispatchable_sources([source])
    provider = _provider(max_output_tokens=max_output_tokens)
    wire_model = _make_wire_model(provider_wire_schema())
    attempts: list[dict[str, Any]] = []
    prompt = private_prompt(source)
    if provider.estimate_input_tokens(response_model=wire_model, prompt=prompt) > provider.config.max_request_input_tokens:
        return None, {"status": "input_too_long", "attempts": attempts,
                      "issues": [{"path": "/", "message": "request exceeds configured input-token ceiling before dispatch"}]}
    result, request_body, elapsed, error_type = _run_one_call(provider, wire_model, prompt, "experiment1_factual_extraction")
    call_row = _record_reply(run_dir, source, first_attempt, "initial", result, request_body,
                             elapsed, error_type, chunk_index)
    attempts.append(call_row)
    if error_type:
        return None, {"status": "failed", "attempts": attempts, "issues": [{"path": "/", "message": "Provider request failed"}]}
    if call_row["status"] == "model_mismatch":
        return None, {"status": "model_mismatch", "attempts": attempts, "issues": [{"path": "/", "message": "returned model ID differs from requested model ID"}]}
    candidate = result.get("value")
    if candidate is None:
        return None, {"status": "invalid_provider_response", "attempts": attempts,
                       "issues": [{"path": "/", "message": "no complete structured function arguments were returned"}]}
    issues, offsets = validate_extraction(candidate, source)
    if issues and allow_repair and isinstance(candidate, dict):
        if len(attempts) >= max_requests:
            return candidate, {"status": "request_limit_reached", "attempts": attempts,
                               "issues": issues, "source_offsets": offsets}
        candidate, repair_outcome = _targeted_repair(
            source, run_dir, provider, candidate, issues, offsets,
            first_attempt=first_attempt + len(attempts),
            max_requests=max_requests - len(attempts), chunk_index=chunk_index)
        attempts.extend(repair_outcome["attempts"])
        issues = repair_outcome["issues"]
        offsets = repair_outcome.get("source_offsets", offsets)
    return candidate, {"status": "completed" if not issues else "validation_failed",
                       "attempts": attempts, "issues": issues, "source_offsets": offsets}


def _utf8_chunks(value: str, max_bytes: int) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_bytes = 0
    for character in value:
        character_bytes = len(character.encode("utf-8"))
        if current and current_bytes + character_bytes > max_bytes:
            chunks.append("".join(current))
            current = []
            current_bytes = 0
        current.append(character)
        current_bytes += character_bytes
    if current:
        chunks.append("".join(current))
    return chunks


def split_source(source: CaseSource, provider, wire_model, max_input_tokens: int = 95_000) -> list[CaseSource]:
    """Split oversized requests only at paragraph or Unicode character boundaries."""
    def within_limit(paragraphs: tuple[SourceParagraph, ...]) -> bool:
        chunk = replace(source, paragraphs=paragraphs)
        return provider.estimate_input_tokens(response_model=wire_model, prompt=private_prompt(chunk)) <= max_input_tokens

    grouped: list[list[SourceParagraph]] = []
    current: list[SourceParagraph] = []
    for paragraph in source.paragraphs:
        candidate = (*current, paragraph)
        if within_limit(candidate):
            current.append(paragraph)
            continue
        if current:
            grouped.append(current)
            current = []
        if within_limit((paragraph,)):
            current = [paragraph]
            continue
        empty_source = replace(source, paragraphs=())
        overhead = provider.estimate_input_tokens(
            response_model=wire_model,
            prompt=private_prompt(empty_source),
        )
        byte_budget = max(1, max_input_tokens - overhead - 1024)
        pieces = _utf8_chunks(paragraph.text, byte_budget)
        offset = 0
        for piece in pieces:
            split_paragraph = SourceParagraph(paragraph.source_id, piece, paragraph.start + offset,
                                              paragraph.start + offset + len(piece))
            offset += len(piece)
            if not within_limit((split_paragraph,)):
                raise ValueError("a source segment exceeds the configured request limit")
            grouped.append([split_paragraph])
    if current:
        grouped.append(current)
    if not grouped:
        grouped = [[]]
    result: list[CaseSource] = []
    for rows in grouped:
        result.append(replace(source, paragraphs=tuple(rows)))
    return result


def _load_case_state(run_dir: Path, source: CaseSource) -> dict[str, Any] | None:
    status_path = _case_status_path(run_dir, source.case_id)
    if not status_path.exists():
        return None
    status = json.loads(status_path.read_text(encoding="utf-8"))
    if (status.get("case_id") != source.case_id or status.get("input_sha256") != source.source_sha256
            or status.get("source_snapshot_sha256") != source_snapshot_sha256(source.paragraphs)):
        raise ValueError("stored case state uses a different case ID or source snapshot")
    return status


def _load_completed_chunk(case_dir: Path, chunk_index: int, chunk: CaseSource) -> dict[str, Any] | None:
    chunk_hash = sha256_bytes(canonical_json(chunk.provider_input()).encode("utf-8"))
    paths = sorted((case_dir / "candidate_chunks").glob(f"chunk_{chunk_index:03d}_attempt_*.private.json"),
                   reverse=True)
    for path in paths:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved.get("chunk_sha256") != chunk_hash or saved.get("status") != "completed":
            continue
        candidate = saved.get("candidate")
        issues, _ = validate_extraction(candidate, chunk)
        if not issues:
            return candidate
    return None


def _load_latest_candidate_chunk(case_dir: Path, chunk_index: int,
                                 chunk: CaseSource) -> dict[str, Any] | None:
    """Load the newest source-matched candidate so a retry can repair it locally."""
    chunk_hash = sha256_bytes(canonical_json(chunk.provider_input()).encode("utf-8"))
    paths = sorted((case_dir / "candidate_chunks").glob(f"chunk_{chunk_index:03d}_attempt_*.private.json"),
                   reverse=True)
    for path in paths:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved.get("chunk_sha256") != chunk_hash:
            continue
        candidate = saved.get("candidate")
        if isinstance(candidate, dict):
            return candidate
    return None


def execute_case(source: CaseSource, run_dir: Path, *, allow_repair: bool = True,
                 max_output_tokens: int = 24_000) -> dict[str, Any]:
    require_dispatchable_sources([source])
    existing = _load_case_state(run_dir, source)
    if existing is not None and existing.get("status") == "completed":
        extraction_path = _case_status_path(run_dir, source.case_id).parent / "clinical_extraction.json"
        candidate = json.loads(extraction_path.read_text(encoding="utf-8"))
        issues, _ = validate_extraction(candidate, source)
        if issues:
            raise ValueError("saved completed extraction no longer passes fixed schema and source validation")
        return existing
    case_dir = run_dir / "cases" / source.case_id
    _ensure_private_directory(case_dir)
    atomic_write_json(case_dir / "source_manifest.private.json", source.private_manifest_row())
    atomic_write_json(case_dir / "source.private.json", {
        **source.private_manifest_row(),
        "source_text": source.text,
        "source_paragraphs": [asdict(paragraph) for paragraph in source.paragraphs],
    })
    prior_attempts = recorded_attempts(case_dir, existing or {})
    next_attempt = max((row.get("attempt", 0) for row in prior_attempts), default=0) + 1
    status = {
        **source.private_manifest_row(),
        "status": "in_progress",
        "attempts": prior_attempts,
        "started_at_utc": existing.get("started_at_utc") if existing else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    atomic_write_json(_case_status_path(run_dir, source.case_id), status)
    provider = _provider()
    wire_model = _make_wire_model(provider_wire_schema())
    chunks = split_source(source, provider, wire_model)
    partial = {"schema_version": "0.1.0", "case_id": source.case_id,
               **{field: [] for field in ARRAY_FIELDS}}
    chunk_outcomes = []
    issues: list[dict[str, Any]] = []
    for chunk_index, chunk in enumerate(chunks, start=1):
        cached_candidate = _load_completed_chunk(case_dir, chunk_index, chunk)
        if cached_candidate is not None:
            for field in ARRAY_FIELDS:
                partial[field].extend(cached_candidate.get(field, []))
            chunk_outcomes.append({"chunk": chunk_index, "status": "reused_valid_cached_chunk",
                                   "validation_issue_count": 0})
            atomic_write_json(case_dir / "candidate.partial.private.json", partial)
            status.update({"status": "in_progress", "chunk_outcomes": chunk_outcomes})
            atomic_write_json(_case_status_path(run_dir, source.case_id), status)
            continue
        saved_candidate = _load_latest_candidate_chunk(case_dir, chunk_index, chunk)
        if saved_candidate is not None:
            saved_issues, saved_offsets = validate_extraction(saved_candidate, chunk)
            if not saved_issues:
                for field in ARRAY_FIELDS:
                    partial[field].extend(saved_candidate.get(field, []))
                chunk_outcomes.append({"chunk": chunk_index, "status": "reused_valid_cached_chunk",
                                       "validation_issue_count": 0})
                atomic_write_json(case_dir / "candidate.partial.private.json", partial)
                status.update({"status": "in_progress", "chunk_outcomes": chunk_outcomes})
                atomic_write_json(_case_status_path(run_dir, source.case_id), status)
                continue
            chunk_status = "validation_failed"
            if allow_repair and len(status["attempts"]) < MAX_CASE_REQUESTS:
                provider = _provider(max_output_tokens=max_output_tokens)
                repaired_candidate, repair_outcome = _targeted_repair(
                    chunk, run_dir, provider, saved_candidate, saved_issues, saved_offsets,
                    first_attempt=next_attempt, max_requests=MAX_CASE_REQUESTS - len(status["attempts"]),
                    chunk_index=chunk_index,
                )
                status["attempts"].extend(repair_outcome["attempts"])
                next_attempt = max((row.get("attempt", 0) for row in status["attempts"]), default=0) + 1
                saved_issues = repair_outcome["issues"]
                saved_offsets = repair_outcome.get("source_offsets", saved_offsets)
                chunk_status = repair_outcome["status"]
                candidate_dir = case_dir / "candidate_chunks"
                candidate_dir.mkdir(mode=0o700, exist_ok=True)
                candidate_dir.chmod(0o700)
                atomic_write_json(candidate_dir / f"chunk_{chunk_index:03d}_attempt_{next_attempt - 1:03d}.private.json",
                                  {"chunk": chunk_index,
                                   "chunk_sha256": sha256_bytes(canonical_json(chunk.provider_input()).encode("utf-8")),
                                   "status": repair_outcome["status"],
                                   "candidate": repaired_candidate, "issues": saved_issues})
                saved_candidate = repaired_candidate
            for field in ARRAY_FIELDS:
                rows = saved_candidate.get(field)
                if isinstance(rows, list):
                    partial[field].extend(rows)
            if not saved_issues:
                chunk_status = "completed"
            chunk_outcomes.append({"chunk": chunk_index,
                                   "status": chunk_status,
                                   "validation_issue_count": len(saved_issues)})
            issues.extend({**issue, "chunk": chunk_index} for issue in saved_issues)
            atomic_write_json(case_dir / "candidate.partial.private.json", partial)
            status.update({"status": "in_progress", "chunk_outcomes": chunk_outcomes})
            atomic_write_json(_case_status_path(run_dir, source.case_id), status)
            if status["attempts"] and status["attempts"][-1]["status"] == "interrupted_by_operator":
                raise KeyboardInterrupt
            continue
        if len(status["attempts"]) >= MAX_CASE_REQUESTS:
            chunk_outcomes.append({"chunk": chunk_index, "status": "request_limit_reached"})
            issues.append({"path": f"/chunks/{chunk_index}", "message": "per-case model request limit reached"})
            continue
        candidate_piece, outcome = _request_with_repair(
            chunk, run_dir, allow_repair=allow_repair,
            first_attempt=next_attempt, max_requests=MAX_CASE_REQUESTS - len(status["attempts"]),
            chunk_index=chunk_index, max_output_tokens=max_output_tokens,
        )
        status["attempts"].extend(outcome["attempts"])
        next_attempt = max((row.get("attempt", 0) for row in status["attempts"]), default=0) + 1
        chunk_outcomes.append({"chunk": chunk_index, "status": outcome["status"],
                               "validation_issue_count": len(outcome.get("issues", []))})
        issues.extend({**issue, "chunk": chunk_index} for issue in outcome.get("issues", []))
        if candidate_piece is not None:
            chunk_dir = case_dir / "candidate_chunks"
            chunk_dir.mkdir(mode=0o700, exist_ok=True)
            chunk_dir.chmod(0o700)
            atomic_write_json(chunk_dir / f"chunk_{chunk_index:03d}_attempt_{next_attempt - len(outcome['attempts']):03d}.private.json",
                              {"chunk": chunk_index,
                               "chunk_sha256": sha256_bytes(canonical_json(chunk.provider_input()).encode("utf-8")),
                               "status": outcome["status"],
                               "candidate": candidate_piece, "issues": outcome.get("issues", [])})
        if isinstance(candidate_piece, dict):
            for field in ARRAY_FIELDS:
                rows = candidate_piece.get(field)
                if isinstance(rows, list):
                    partial[field].extend(rows)
        atomic_write_json(case_dir / "candidate.partial.private.json", partial)
        status.update({"status": "in_progress", "chunk_outcomes": chunk_outcomes})
        atomic_write_json(_case_status_path(run_dir, source.case_id), status)
        if status["attempts"] and status["attempts"][-1]["status"] == "interrupted_by_operator":
            raise KeyboardInterrupt
    removed_duplicates = 0
    for field in ARRAY_FIELDS:
        unique = {}
        for record in partial[field]:
            unique.setdefault(canonical_json(record), record)
        removed_duplicates += len(partial[field]) - len(unique)
        partial[field] = list(unique.values())
    final_issues, final_offsets = validate_extraction(partial, source)
    issues.extend(final_issues)
    status_value = "completed" if not issues else ("partial_failed" if any(partial[field] for field in ARRAY_FIELDS) else "failed")
    outcome = {"status": status_value, "issues": deduplicate_issue_paths(issues),
               "source_offsets": final_offsets}
    status.update({
        "status": outcome["status"],
        "chunk_outcomes": chunk_outcomes,
        "validation_issue_count": len(outcome["issues"]),
        "validation_issues": outcome["issues"],
        "source_chunk_count": len(chunks),
        "exact_duplicates_removed": removed_duplicates,
        "completed_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "provider_usage_unknown": any(row["input_tokens"] is None or row["output_tokens"] is None
                                       for row in status["attempts"]),
    })
    atomic_write_json(case_dir / "candidate.partial.private.json", partial)
    if outcome["status"] == "completed":
        atomic_write_json(case_dir / "clinical_extraction.json", partial)
        atomic_write_json(case_dir / "source_offsets.private.json", outcome["source_offsets"])
    atomic_write_json(_case_status_path(run_dir, source.case_id), status)
    return status


def recorded_attempts(case_dir: Path, status: dict[str, Any]) -> list[dict[str, Any]]:
    attempts = {attempt["attempt"]: attempt for attempt in status.get("attempts") or []}
    for receipt_path in sorted((case_dir / "receipts").glob("attempt_*.json")):
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        if receipt["attempt"] not in attempts:
            attempts[receipt["attempt"]] = {key: value for key, value in receipt.items()
                                            if key not in ("request_body", "provider_response")}
    return [attempts[key] for key in sorted(attempts)]


def write_queue_manifest(run_dir: Path, cases: list[CaseSource], *, seed: int, stage: str,
                         model_id: str = MODEL_ID, reasoning_effort: str = "high",
                         max_output_tokens: int = 24_000,
                         authorization_basis: str | None = None,
                         source_mode: str = "field_packets",
                         population_count: int | None = None,
                         population_sha256: str | None = None) -> None:
    created_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    queue = {
        "experiment": "TTBM Experiment 1",
        "protocol_version": "0.1.0",
        "schema_sha256": sha256_bytes(SCHEMA_PATH.read_bytes()),
        "protocol_sha256": sha256_bytes(PROTOCOL_PATH.read_bytes()),
        "pipeline_sha256": sha256_bytes(Path(__file__).read_bytes()),
        "dispatch_policy": DISPATCH_POLICY,
        "prompt_sha256": sha256_bytes(PROMPT_PATH.read_bytes()),
        "created_at_utc": created_at,
        "git_commit": _git_commit(ROOT),
        "source_mode": source_mode,
        "source_scope": (["patient_input/Set-1_field_packets", "patient_input/Set-2_field_packets"]
                          if source_mode == "field_packets" else ["archived sources/patient.json"]),
        "population_case_count": population_count,
        "population_snapshot_sha256": population_sha256,
        "case_count": len(cases),
        "sampling": {"method": "random.Random(seed).sample(sorted(case_id))", "seed": seed,
                     "selected_case_ids": [case.case_id for case in cases]},
        "stage": stage,
        "provider": "Boyue",
        "provider_host": AUTHORIZED_HOST,
        "requested_model_id": model_id,
        "reasoning_effort": reasoning_effort,
        "temperature": 0.0,
        "max_output_tokens": max_output_tokens,
        "max_request_timeout_seconds": 480,
        "authorization_basis": authorization_basis,
        "sources": {case.case_id: case.source_sha256 for case in cases},
        "source_snapshots": {case.case_id: source_snapshot_sha256(case.paragraphs) for case in cases},
    }
    run_manifest_path = run_dir / "manifest.private.json"
    if run_manifest_path.exists():
        manifest = json.loads(run_manifest_path.read_text(encoding="utf-8"))
        contract = ("schema_sha256", "protocol_sha256", "prompt_sha256", "pipeline_sha256",
                    "requested_model_id", "max_output_tokens", "dispatch_policy")
        if any(manifest.get(key) != queue[key] for key in contract):
            raise ValueError("run directory uses a different execution contract. Use a fresh private run directory.")
    else:
        manifest = {key: queue[key] for key in (
            "experiment", "protocol_version", "schema_sha256", "protocol_sha256", "prompt_sha256",
            "pipeline_sha256", "dispatch_policy", "git_commit",
            "provider", "provider_host", "requested_model_id", "reasoning_effort", "temperature",
            "max_output_tokens", "max_request_timeout_seconds", "authorization_basis",
        )}
        manifest["created_at_utc"] = created_at
        manifest["stages"] = []
    queue_name = f"{stage}_{source_mode}_{created_at.replace(':', '')}_{uuid.uuid4().hex}.private.json"
    manifest["stages"].append({"stage": stage, "source_mode": source_mode,
                               "queue_manifest": f"queues/{queue_name}",
                               "case_count": len(cases), "seed": seed,
                               "max_output_tokens": max_output_tokens})
    queue_dir = run_dir / "queues"
    queue_dir.mkdir(mode=0o700, exist_ok=True)
    queue_dir.chmod(0o700)
    atomic_write_json(queue_dir / queue_name, queue)
    case_sources_dir = run_dir / "source_manifests"
    case_sources_dir.mkdir(mode=0o700, exist_ok=True)
    case_sources_dir.chmod(0o700)
    atomic_write_json(case_sources_dir / queue_name, [case.private_manifest_row() for case in cases])
    atomic_write_json(run_manifest_path, manifest)


def _git_commit(root: Path) -> str | None:
    import subprocess
    result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def provider_preflight(args: argparse.Namespace) -> int:
    """Verify catalog access and a small synthetic structured call, without patient data."""
    from mdt_v10 import http

    output_dir = Path(args.out_dir).resolve()
    _ensure_private_directory(output_dir)
    provider = _provider(max_output_tokens=512)
    catalog_url = provider.url.removesuffix("/chat/completions") + "/models"
    started = time.monotonic()
    catalog_record: dict[str, Any] = {"endpoint_host": AUTHORIZED_HOST, "requested_model_id": MODEL_ID}
    try:
        response = http.request("GET", catalog_url, timeout_seconds=30,
                                headers={"Authorization": f"Bearer {provider.api_key}"})
        envelope = response.json()
        model_rows = envelope.get("data", []) if isinstance(envelope, dict) else []
        available_ids = [row.get("id") for row in model_rows
                         if isinstance(row, dict) and isinstance(row.get("id"), str)]
        catalog_record.update({"status": "verified", "http_status": response.status_code,
                               "requested_model_available": MODEL_ID in available_ids,
                               "available_model_count": len(available_ids),
                               "elapsed_seconds": round(time.monotonic() - started, 6)})
    except Exception as exc:
        catalog_record.update({"status": "failed", "error_type": type(exc).__name__,
                               "elapsed_seconds": round(time.monotonic() - started, 6)})
        atomic_write_json(output_dir / "provider_preflight.private.json", {
            "catalog": catalog_record, "synthetic_probe": {"status": "not_run"},
            "model_id": MODEL_ID, "reasoning_effort": "high",
        })
        print(json.dumps({"catalog_status": "failed", "synthetic_probe": "not_run"}, ensure_ascii=False))
        return 2
    if not catalog_record["requested_model_available"]:
        atomic_write_json(output_dir / "provider_preflight.private.json", {
            "catalog": catalog_record, "synthetic_probe": {"status": "not_run"},
            "model_id": MODEL_ID, "reasoning_effort": "high",
        })
        print(json.dumps({"catalog_status": "verified", "requested_model_available": False,
                          "synthetic_probe": "not_run"}, ensure_ascii=False))
        return 2

    schema = {"type": "object", "properties": {"probe": {"type": "string", "enum": ["ok"]}},
              "required": ["probe"], "additionalProperties": False}
    probe_provider = _provider(max_output_tokens=512, wire_schema=schema)
    response_model = _make_wire_model(schema)
    response_model.__name__ = "Experiment1SyntheticProbe"
    prompt = "Return probe=ok for this synthetic protocol check. No patient data is supplied."
    result, request_body, elapsed, error_type = _run_one_call(
        probe_provider, response_model, prompt, "experiment1_synthetic_provider_preflight")
    reply = result.get("reply")
    value = result.get("value")
    valid = (error_type is None and isinstance(value, dict) and value == {"probe": "ok"}
             and getattr(reply, "model_name", None) == MODEL_ID)
    usage = getattr(reply, "usage", None) if reply else None
    response = result.get("response")
    probe = {
        "status": "verified" if valid else "failed",
        "requested_model_id": MODEL_ID,
        "returned_model_id": getattr(reply, "model_name", None) if reply else None,
        "reasoning_effort": "high",
        "temperature": 0.0,
        "max_output_tokens": 512,
        "finish_reason": getattr(reply, "finish_reason", None) if reply else None,
        "input_tokens": getattr(usage, "input_tokens", None) if usage else None,
        "output_tokens": getattr(usage, "output_tokens", None) if usage else None,
        "reasoning_tokens": getattr(usage, "reasoning_tokens", None) if usage else None,
        "elapsed_seconds": round(elapsed, 6),
        "error_type": error_type,
        "schema_valid": valid,
    }
    atomic_write_json(output_dir / "provider_preflight.private.json", {
        "catalog": catalog_record,
        "synthetic_probe": probe,
        "request_body": request_body,
        "provider_response": response,
        "monetary_cost": "unknown",
    })
    print(json.dumps({"catalog_status": catalog_record["status"],
                      "requested_model_available": True,
                      "synthetic_probe": probe}, ensure_ascii=False))
    return 0 if valid else 2


def latest_stage_queue(run_dir: Path, stage: str, mode: str) -> Path | None:
    manifest_path = run_dir / "manifest.private.json"
    if not manifest_path.is_file():
        return None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in reversed(manifest.get("stages", [])):
        if entry.get("stage") == stage and entry.get("source_mode") == mode:
            relative = Path(entry["queue_manifest"])
            if relative.parent != Path("queues"):
                raise ValueError("malformed stage queue path")
            return run_dir / relative
    return None


def stage_sources(queue_path: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    queue = json.loads(queue_path.read_text(encoding="utf-8"))
    if (queue.get("schema_sha256") != sha256_bytes(SCHEMA_PATH.read_bytes())
            or (queue.get("protocol_sha256") is not None
                and queue["protocol_sha256"] != sha256_bytes(PROTOCOL_PATH.read_bytes()))):
        raise ValueError("stage queue does not match the frozen study contract")
    case_ids = queue["sampling"]["selected_case_ids"]
    path = queue_path.parent.parent / "source_manifests" / queue_path.name
    rows = json.loads(path.read_text(encoding="utf-8"))
    sources = {row["case_id"]: row for row in rows}
    if (len(rows) != queue["case_count"] or len(sources) != len(rows)
            or list(sources) != case_ids
            or any(not re.fullmatch(r"[A-Za-z0-9_-]+", case_id) for case_id in sources)):
        raise ValueError("stage queue does not match its source manifest")
    fingerprints = {case_id: row["input_sha256"] for case_id, row in sources.items()}
    if "sources" in queue and queue["sources"] != fingerprints:
        raise ValueError("stage queue source hashes do not match its source manifest")
    if queue.get("dispatch_policy") and queue.get("source_snapshots") != {
        case_id: row.get("source_snapshot_sha256") for case_id, row in sources.items()
    }:
        raise ValueError("stage queue paragraph snapshots do not match its source manifest")
    return queue, sources


def require_stage_gate(run_dir: Path, stage: str, mode: str,
                       population: list[CaseSource] | None = None) -> None:
    from .analysis import _case_data

    queue_path = latest_stage_queue(run_dir, stage, mode)
    gate_path = run_dir / "quality" / f"{stage}_gate.private.json"
    if queue_path is None or not gate_path.is_file():
        raise ValueError(f"expansion requires a passing S10 {stage} technical gate")
    gate = json.loads(gate_path.read_text(encoding="utf-8"))
    queue, sources = stage_sources(queue_path)
    if (gate.get("pass") is not True or gate.get("queue_sha256") != sha256_bytes(queue_path.read_bytes())
            or queue.get("dispatch_policy") != DISPATCH_POLICY
            or queue.get("pipeline_sha256") != sha256_bytes(Path(__file__).read_bytes())):
        raise ValueError(f"expansion requires a current S10 {stage} gate on approved source material")
    cases, extractions, _ = _case_data(run_dir, "smoke" if stage == "smoke" else "pilot")
    if set(sources) != set(extractions) or any(
        cases[case_id]["status"] != "completed"
        or not any(extraction.get(field) for field in ARRAY_FIELDS)
        for case_id, extraction in extractions.items()
    ):
        raise ValueError(f"S10 {stage} source or extraction no longer matches the approved gate")
    if population is not None:
        current = {case.case_id: case.source_sha256 for case in population}
        if (queue.get("population_case_count") != len(current)
                or queue.get("population_snapshot_sha256") != sha256_bytes(canonical_json(current).encode())
                or any(current.get(case_id) != row["input_sha256"] for case_id, row in sources.items())):
            raise ValueError("current field-packet population does not match the frozen pilot queue")


def run_stage(args: argparse.Namespace) -> int:
    if not isinstance(args.authorization_basis, str) or not args.authorization_basis.strip():
        raise ValueError("a hospital approval reference is required for the selected sources and endpoint")
    with run_lock(Path(args.run_dir).resolve()):
        return _run_stage(args)


def _run_stage(args: argparse.Namespace) -> int:
    if args.model != MODEL_ID:
        raise ValueError("the fixed study requires the exact deepseek-v4-pro model ID")
    root = Path(args.root).resolve()
    if args.source_mode == "field_packets":
        cases = load_field_packet_cases(root)
    elif args.archive_zip:
        cases = load_archive_zip(Path(args.archive_zip).resolve())
    else:
        raise ValueError("archive mode requires --archive-zip to select an explicit source ZIP")
    if not cases:
        raise ValueError("selected source mode contains no usable patient source paragraphs")
    run_dir = Path(args.run_dir).resolve()
    if args.stage == "smoke":
        count = args.count if args.count is not None else min(5, len(cases))
        if not 3 <= count <= 5:
            raise ValueError("the technical smoke must select 3–5 real source cases")
        selected = reproducible_sample(cases, count, args.seed)
    elif args.stage == "pilot":
        if args.source_mode != "field_packets":
            raise ValueError("the 30–50 case pilot uses the field packet cohort")
        count = args.count if args.count is not None else min(45, len(cases))
        if len(cases) < 30 and count != len(cases):
            raise ValueError("the pilot uses all cases when fewer than 30 are available")
        if len(cases) >= 30 and not 30 <= count <= 50:
            raise ValueError("pilot sample size must be 30–50 when at least 30 cases are available")
        selected = reproducible_sample(cases, count, args.seed)
    else:
        if args.source_mode != "field_packets":
            raise ValueError("full-cohort expansion is defined for the field packet cohort")
        selected = cases
    require_dispatchable_sources(selected)
    if args.stage == "pilot":
        manifest = json.loads((run_dir / "manifest.private.json").read_text(encoding="utf-8")) if (
            run_dir / "manifest.private.json").is_file() else {}
        smoke_stages = [entry for entry in manifest.get("stages", []) if entry["stage"] == "smoke"]
        smoke_mode = smoke_stages[-1]["source_mode"] if smoke_stages else "archive"
        require_stage_gate(run_dir, "smoke", smoke_mode)
    elif args.stage == "full":
        require_stage_gate(run_dir, "pilot", "field_packets", population=cases)
    queue_path = latest_stage_queue(run_dir, args.stage, args.source_mode)
    if queue_path is not None:
        old_queue, old_sources = stage_sources(queue_path)
        if (old_queue["sampling"]["seed"] != args.seed
                or old_queue["sampling"]["selected_case_ids"] != [case.case_id for case in selected]
                or old_queue.get("population_snapshot_sha256") != sha256_bytes(canonical_json(
                    {case.case_id: case.source_sha256 for case in cases}).encode())
                or {key: row["input_sha256"] for key, row in old_sources.items()}
                != {case.case_id: case.source_sha256 for case in selected}):
            raise ValueError("selected cases or source hashes changed. Use a fresh private run directory.")
    for source in selected:
        _load_case_state(run_dir, source)
    population_hash = sha256_bytes(canonical_json({case.case_id: case.source_sha256 for case in cases}).encode())
    write_queue_manifest(run_dir, selected, seed=args.seed, stage=args.stage,
                         model_id=args.model, reasoning_effort="high",
                         max_output_tokens=args.max_output_tokens,
                         authorization_basis=args.authorization_basis,
                         source_mode=args.source_mode,
                         population_count=len(cases), population_sha256=population_hash)
    results = []
    for source in selected:
        try:
            status = execute_case(source, run_dir, allow_repair=not args.no_repair,
                                  max_output_tokens=args.max_output_tokens)
        except Exception as exc:
            previous = _load_case_state(run_dir, source) or {}
            previous["attempts"] = recorded_attempts(_case_status_path(run_dir, source.case_id).parent, previous)
            status = {
                **source.private_manifest_row(),
                **previous,
                "status": "failed_before_or_during_request",
                "error_type": type(exc).__name__,
                "provider_usage_unknown": True,
            }
            atomic_write_json(_case_status_path(run_dir, source.case_id), status)
        results.append(status)
        print(json.dumps({
            "case_id": status["case_id"],
            "status": status["status"],
            "attempts": len(status.get("attempts", [])),
            "validation_issue_count": status.get("validation_issue_count"),
        }, ensure_ascii=False))
    summary = {
        "stage": args.stage,
        "seed": args.seed,
        "requested_count": len(selected),
        "completed_count": sum(row["status"] == "completed" for row in results),
        "failed_count": sum(row["status"] != "completed" for row in results),
        "run_dir": str(run_dir),
    }
    atomic_write_json(run_dir / f"{args.stage}_summary.private.json", summary)
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["failed_count"] == 0 else 2


def source_inventory(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    cases = load_field_packet_cases(root)
    by_dataset: dict[str, list[CaseSource]] = defaultdict(list)
    for case in cases:
        by_dataset[case.dataset].append(case)
    patient_ids = {case.patient_id for case in cases if case.patient_id}
    cross_dataset = {
        case.patient_id for case in by_dataset.get("Set-1", []) if case.patient_id
    } & {
        case.patient_id for case in by_dataset.get("Set-2", []) if case.patient_id
    }
    result: dict[str, Any] = {
        "source_scope": {
            dataset: {
                "case_count": len(rows),
                "unique_source_mapping_key_count": len({row.patient_id for row in rows if row.patient_id}),
                "unmapped_case_count": sum(row.patient_id is None for row in rows),
                "unique_input_hash_count": len({row.source_sha256 for row in rows}),
            }
            for dataset, rows in sorted(by_dataset.items())
        },
        "combined_case_count": len(cases),
        "combined_unique_source_mapping_keys": len(patient_ids),
        "cross_dataset_mapping_key_overlap": len(cross_dataset),
        "independent_patient_count": None,
        "archives": None,
    }
    if args.archive_root:
        archives, archive_counts = _archive_sources(sorted(Path(args.archive_root).resolve().rglob("*.zip")))
        packet_hashes = {case.source_sha256 for case in cases}
        result["archives"] = {
            **archive_counts,
            "exact_packet_hash_matches": len({case.source_sha256 for case in archives} & packet_hashes),
            "patient_ids_available": False,
            "use_scope": "technical smoke only unless independently mapped",
        }
    if args.archive_zip:
        archive_cases, archive_counts = _archive_sources([Path(args.archive_zip).resolve()])
        result["selected_archive"] = {**archive_counts,
                                      "exact_packet_hash_matches": len({case.source_sha256 for case in archive_cases} &
                                                                       {case.source_sha256 for case in cases}),
                                      "patient_ids_available": False,
                                      "use_scope": "technical smoke only unless independently mapped"}
    result["field_packets_with_direct_identifier_markers"] = sum(
        has_direct_identifier(case.text) for case in cases)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    inventory = subparsers.add_parser("inventory", help="Count authorized source scope without printing patient-level identifiers")
    inventory.add_argument("--root", default=str(ROOT))
    inventory.add_argument("--archive-root")
    inventory.set_defaults(function=source_inventory)
    preflight = subparsers.add_parser("preflight", help="Verify the exact Provider model with a synthetic request")
    preflight.add_argument("--out-dir", required=True)
    preflight.set_defaults(function=provider_preflight)
    run = subparsers.add_parser("run", help="Run one frozen extraction stage into a private local directory")
    run.add_argument("--root", default=str(ROOT))
    run.add_argument("--run-dir", required=True)
    run.add_argument("--stage", choices=["smoke", "pilot", "full"], required=True)
    run.add_argument("--count", type=int)
    run.add_argument("--seed", type=int, default=20261213)
    run.add_argument("--model", default=MODEL_ID)
    run.add_argument("--max-output-tokens", type=int, default=24_000)
    run.add_argument("--source-mode", choices=["field_packets", "archive"], default="field_packets")
    run.add_argument("--archive-zip")
    run.add_argument("--authorization-basis", required=True,
                     help="Private reference to hospital approval of the de-identified source and endpoint")
    run.add_argument("--no-repair", action="store_true")
    run.set_defaults(function=run_stage)
    inventory.add_argument("--archive-zip")
    analyze = subparsers.add_parser("analyze", help="Flatten private tables and calculate frozen S01–S10 aggregates")
    analyze.add_argument("--run-dir", required=True)
    analyze.add_argument("--scope", choices=["smoke", "pilot", "cohort"], required=True)
    analyze.add_argument("--public-dir")
    analyze.set_defaults(function=_run_analysis)
    return parser


def _run_analysis(args: argparse.Namespace) -> int:
    from .analysis import analyze_run

    return analyze_run(args)


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    return args.function(args)


if __name__ == "__main__":
    raise SystemExit(main())
