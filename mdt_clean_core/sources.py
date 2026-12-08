"""Load one operator-authorized consultation snapshot from UTF-8 originals."""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date
import hashlib
import json
from pathlib import Path
import re


EVIDENCE_TYPES = frozenset({"guideline", "paper", "label", "database", "synthetic"})


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_digest(value) -> str:
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(data.encode("ascii"))


def read_json(data: bytes):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON field: {key}")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError(f"invalid JSON constant: {value}")

    return json.loads(data, object_pairs_hook=unique, parse_constant=invalid_constant)


def latest_date(value: str | None) -> date | None:
    """A partial date is usable only once its entire known period has elapsed."""
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2})?)?", value):
        raise ValueError("availability dates must use YYYY, YYYY-MM or YYYY-MM-DD")
    parts = [int(part) for part in value.split("-")]
    if len(parts) == 1:
        return date(parts[0], 12, 31)
    year, month = parts[:2]
    return date(year, month, parts[2] if len(parts) == 3 else monthrange(year, month)[1])


def fields(row, required, optional=()):
    if not isinstance(row, dict) or set(required) - row.keys() or row.keys() - set(required) - set(optional):
        raise ValueError("invalid manifest fields")


def nonblank(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("source metadata must be nonempty text")
    return value


@dataclass(frozen=True)
class Original:
    kind: str
    title: str
    path: Path
    digest: str
    available_at: str | None
    published_at: str | None
    citation: str | None
    text: str
    start: int
    end: int

    def location(self):
        return {
            "path": str(self.path), "sha256": self.digest,
            "authorized_range": [self.start, self.end],
        }

    def description(self):
        value = {"title": self.title, "type": self.kind, "available_at": self.available_at}
        if self.published_at is not None:
            value["published_at"] = self.published_at
        if self.citation is not None:
            value["citation"] = self.citation
        return value


def load_snapshot(manifest_path: Path):
    manifest_path = manifest_path.resolve()
    raw = manifest_path.read_bytes()
    manifest = read_json(raw)
    fields(manifest, ("consultation", "patient_key", "clinical_as_of", "knowledge_cutoff",
                      "patient_sources", "evidence_sources"))
    nonblank(manifest["consultation"])
    patient_key = nonblank(manifest["patient_key"])
    for key in ("clinical_as_of", "knowledge_cutoff"):
        value = manifest[key]
        if value is not None and (not isinstance(value, str) or len(value) != 10 or latest_date(value) is None):
            raise ValueError("consultation cutoffs must use YYYY-MM-DD or null")

    pending, held = [], []
    identities = {"patient_sources": set(), "evidence_sources": set()}
    path_digests = {}
    held_ranges = {}
    for group, cutoff_key in (("patient_sources", "clinical_as_of"), ("evidence_sources", "knowledge_cutoff")):
        rows = manifest[group]
        if not isinstance(rows, list):
            raise ValueError("source lists are required")
        cutoff = latest_date(manifest[cutoff_key])
        for row in rows:
            required = ("title", "path", "sha256", "available_at")
            optional = ("range", "citation")
            if group == "patient_sources":
                required += ("patient_key",)
            else:
                required += ("type",)
                optional += ("published_at",)
            fields(row, required, optional)
            if group == "patient_sources" and row["patient_key"] != patient_key:
                raise ValueError("patient source belongs to a different patient")
            title = nonblank(row["title"])
            path = (manifest_path.parent / nonblank(row["path"])).resolve()
            expected = row["sha256"]
            if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
                raise ValueError("source SHA-256 is required")
            if path_digests.setdefault(path, expected) != expected:
                raise ValueError(f"conflicting fingerprints for source path: {title}")
            interval = row.get("range")
            if "range" in row and (not isinstance(interval, list) or len(interval) != 2
                                   or any(type(value) is not int for value in interval)
                                   or not 0 <= interval[0] < interval[1]):
                raise ValueError("source range must contain two ordered integer character offsets")
            kind = "patient" if group == "patient_sources" else row["type"]
            if group == "evidence_sources" and (not isinstance(kind, str) or kind not in EVIDENCE_TYPES):
                raise ValueError("unrecognized medical evidence type")
            published = row.get("published_at")
            available = latest_date(row["available_at"])
            publication = latest_date(published)
            citation = row.get("citation")
            if citation is not None:
                nonblank(citation)
            identities[group].update((path, expected))
            if cutoff is not None and (available is None or available > cutoff or (publication and publication > cutoff)):
                held.append({"type": kind, "title": title, "reason": "availability_unknown_or_after_cutoff"})
                held_ranges.setdefault((group, expected), []).append(interval)
                continue
            pending.append((row, group, kind, path))
    if identities["patient_sources"] & identities["evidence_sources"]:
        raise ValueError("patient originals and medical evidence must be separate")
    if not any(kind == "patient" for _, _, kind, _ in pending):
        raise ValueError("no patient source is available in this consultation")
    admitted = []
    for row, group, kind, path in pending:
        data = path.read_bytes()
        if sha256(data) != row["sha256"]:
            raise ValueError(f"original source fingerprint mismatch: {row['title']}")
        text = data.decode("utf-8")
        start, end = row.get("range", [0, len(text)])
        if not 0 <= start < end <= len(text) or not text[start:end].strip():
            raise ValueError(f"empty or invalid source range: {row['title']}")
        for held_interval in held_ranges.get((group, row["sha256"]), ()):
            if held_interval is None or max(start, held_interval[0]) < min(end, held_interval[1]):
                raise ValueError(f"conflicting availability for source range: {row['title']}")
        admitted.append(Original(kind, row["title"], path, row["sha256"], row["available_at"],
                                 row.get("published_at"), row.get("citation"), text, start, end))
    return manifest, sha256(raw), admitted, held
