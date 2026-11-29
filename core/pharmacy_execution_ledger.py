"""Deterministic, body-free projection of pharmacy execution receipts."""
from copy import deepcopy
import json

from core.evidence_receipts import validate_receipt
from skills.evidence_reliability.scripts.handoff import receipt_handle
from skills.evidence_reliability.scripts.identity import SECTION_ALIASES


VERSION = "1.0.0"
LABEL_TOOLS = {"pharmacy_label_lookup", "drug_label_lookup_skill"}
NON_BODY_TOOLS = {
    "normalize_drug_name_skill",
    "list_evidence_corpora",
    "list_run_receipts",
    "evidence_reuse_event",
}
FAILED_STATUSES = {
    "error",
    "no_hits",
    "blocked_by_policy",
    "duplicate_call_suppressed",
    "metadata_only",
}
IDENTITY_KEYS = ("canonical_name", "route", "jurisdiction", "source_version")


def _object(value):
    if not isinstance(value, str):
        return deepcopy(value) if isinstance(value, dict) else {}
    try:
        result = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return result if isinstance(result, dict) else {}


def execution_body_present(row, body=None):
    body = _object(row.get("result_json") if body is None else body)

    def present(value):
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, list):
            return any(present(item) for item in value)
        if isinstance(value, dict):
            return any(present(value.get(key)) for key in (
                "text", "abstract", "content", "passage", "summary", "snippet"))
        return False

    if row.get("tool_name") in LABEL_TOOLS:
        sections = body.get("safety_sections")
        return isinstance(sections, dict) and any(present(text) for text in sections.values())
    return any(present(body.get(key)) for key in ("text", "hits", "articles", "trials"))


def _required_sections(args):
    requested = args.get("required_sections") or []
    if isinstance(requested, str):
        requested = requested.split(",")
    if not isinstance(requested, (list, tuple)):
        return []
    return sorted({
        SECTION_ALIASES.get(str(section).strip(), str(section).strip())
        for section in requested
        if str(section).strip()
    })


def _drug_names(args):
    return [deepcopy(args[key]) for key in ("drug_name", "drug_a", "drug_b")
            if key in args and args[key] is not None]


def _attempt(row, body, args):
    identity = body.get("identity")
    identity = identity if isinstance(identity, dict) else {}
    return {
        "receipt_id": row["receipt_id"],
        "receipt_handle": receipt_handle(row),
        "tool_name": row["tool_name"],
        "args": deepcopy(args),
        "status": deepcopy(body.get("status")),
        "retrieval_status": deepcopy(body.get("retrieval_status")),
        "reason": deepcopy(body.get("reason")),
        "identity": {key: deepcopy(identity[key]) for key in IDENTITY_KEYS if key in identity},
        "required_sections": _required_sections(args),
        "drug_name": deepcopy(args.get("drug_name")),
        "drug_names": _drug_names(args),
        "read_receipt_ids": [],
        "observed_sections": [],
        "covered_ranges": {},
    }


def _read(row, body, args):
    text = body.get("text")
    successful_text = body.get("status") == "success" and isinstance(text, str)
    return {
        "receipt_id": row["receipt_id"],
        "evidence_handle": receipt_handle(row),
        "parent_receipt_id": deepcopy(body.get("parent_receipt_id")),
        "origin_tool_name": deepcopy(body.get("origin_tool_name")),
        "origin_tool_args": _object(body.get("origin_tool_args_json")),
        "source_selector": deepcopy(body.get("source_selector") or ""),
        "offset": deepcopy(body.get("offset")),
        "chars": len(text) if successful_text else 0,
        "truncated": bool(body.get("truncated")),
        "read_required": bool(body.get("read_required")),
        "continuation_offset": deepcopy(body.get("continuation_offset")),
        "next_read": deepcopy(body.get("next_read")),
        "status": deepcopy(body.get("status")),
        "reason": deepcopy(body.get("reason")),
        "args": deepcopy(args),
    }


def _body_capable_parent(row):
    if row["tool_name"] in NON_BODY_TOOLS:
        return False
    body = _object(row.get("result_json"))
    if (body.get("status") in FAILED_STATUSES
            or body.get("retrieval_status") in FAILED_STATUSES):
        return False
    if row["tool_name"] in LABEL_TOOLS:
        sections = body.get("safety_sections")
        return (isinstance(sections, dict)
                and any(isinstance(text, str) and text for text in sections.values()))
    return True


def _coverage_key(selector):
    if selector.startswith("section:"):
        section = selector.split(":", 1)[1]
        return "section:" + SECTION_ALIASES.get(section, section)
    return selector


def _merge_ranges(ranges):
    covered = []
    for start, end in sorted(ranges):
        if covered and start <= covered[-1][1]:
            covered[-1][1] = max(covered[-1][1], end)
        else:
            covered.append([start, end])
    return covered


def build_pharmacy_execution_ledger(receipts, context, pharmacy_scope) -> dict:
    """Build mechanical execution facts without inferring clinical fulfilment."""
    available = {}
    for row in receipts or ():
        if not isinstance(row, dict) or not validate_receipt(row, context):
            continue
        receipt_id = row.get("receipt_id")
        if isinstance(receipt_id, str):
            available.setdefault(receipt_id, row)
    rows = [row for row in available.values() if row.get("scope_id") == pharmacy_scope]

    attempts = []
    attempt_by_id = {}
    parent_rows = {}
    for row in rows:
        if row["tool_name"] == "fetch_evidence_receipt":
            continue
        body = _object(row.get("result_json"))
        attempt = _attempt(row, body, _object(row.get("tool_args_json")))
        attempts.append(attempt)
        attempt_by_id[row["receipt_id"]] = attempt
        parent_rows[row["receipt_id"]] = row

    reads = []
    ranges = {}
    observed = {}
    for row in rows:
        if row["tool_name"] != "fetch_evidence_receipt":
            continue
        body = _object(row.get("result_json"))
        read = _read(row, body, _object(row.get("tool_args_json")))
        reads.append(read)
        parent_id = read["parent_receipt_id"]
        parent = attempt_by_id.get(parent_id)
        if parent is None and parent_id in available:
            parent_row = available[parent_id]
            if parent_row["tool_name"] != "fetch_evidence_receipt":
                parent = _attempt(parent_row, _object(parent_row.get("result_json")),
                                  _object(parent_row.get("tool_args_json")))
                attempts.append(parent)
                attempt_by_id[parent_id] = parent
                parent_rows[parent_id] = parent_row
        if parent is not None:
            parent["read_receipt_ids"].append(row["receipt_id"])
        text = body.get("text")
        offset = read["offset"]
        if (parent is None or not read["chars"] or not isinstance(offset, int)
                or offset < 0 or not _body_capable_parent(parent_rows[parent_id])):
            continue
        key = _coverage_key(read["source_selector"])
        ranges.setdefault(parent_id, {}).setdefault(key, []).append(
            (offset, offset + len(text)))
        if key.startswith("section:"):
            observed.setdefault(parent_id, set()).add(key.split(":", 1)[1])

    for receipt_id, attempt in attempt_by_id.items():
        attempt["observed_sections"] = sorted(observed.get(receipt_id, set()))
        attempt["covered_ranges"] = {
            key: _merge_ranges(values)
            for key, values in sorted(ranges.get(receipt_id, {}).items())
        }

    return {
        "version": VERSION,
        "scope_id": pharmacy_scope,
        "attempts": attempts,
        "reads": reads,
        "model_view": {
            "version": VERSION,
            "scope_id": pharmacy_scope,
            "mechanical_facts_only": True,
            "note": "mechanical facts only; no clinical completion or approval is inferred",
            "clinical_approval": False,
            "attempts": deepcopy(attempts),
            "reads": deepcopy(reads),
        },
    }
