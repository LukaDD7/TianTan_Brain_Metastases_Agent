#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build field-preserving MDT input packets from long-table Excel sources.

This script intentionally avoids clinical feature extraction. It normalizes the
source table shape, preserves source Feature/Value pairs, and writes one
independent Markdown packet per source case.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

import pandas as pd


REQUIRED_COLUMNS = ["id", "Visit", "Feature", "Value"]

PRIMARY_FIELD_ORDER = [
    "住院号",
    "入院时间",
    "年龄",
    "性别",
    "主诉",
    "现病史",
    "既往史",
    "头部MRI",
    "胸部CT",
    "颈椎MRI",
    "胸椎MRI",
    "腰椎MRI",
    "腹盆CT",
    "腹盆MRI",
    "腹部超声",
    "浅表淋巴结超声",
]

DECISION_OUTCOME_FIELDS = [
    "入院诊断",
    "出院诊断",
    "诊疗经过",
    "出院时间",
    "病理诊断",
]

MRI_SIZE_PATTERN = re.compile(
    r"(\d+(?:\.\d+)?\s*[×xX*]\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*(?:mm|cm|毫米|厘米))"
)


@dataclass
class PacketSummary:
    source_case_id: str
    patient_id: str
    output_file: str
    present_fields: list[str]
    unknown_fields: list[str]
    excluded_decision_outcome_field_count: int
    brain_mri_present: bool
    brain_mri_has_size_pattern: bool


def read_long_table(source_path: Path) -> pd.DataFrame:
    """Read only the A:D source columns and validate the long-table schema."""
    df = pd.read_excel(source_path, usecols="A:D", dtype=object)
    df = df.dropna(how="all")
    missing = [col for col in REQUIRED_COLUMNS if col not in df.columns]
    if missing:
        raise ValueError(f"Source table missing required columns: {missing}")

    df = df[REQUIRED_COLUMNS].copy()
    df["id"] = df["id"].map(_cell_to_text)
    df["Visit"] = df["Visit"].map(_cell_to_text)
    df["Feature"] = df["Feature"].map(_cell_to_text)
    df["Value"] = df["Value"].map(_cell_to_text)
    df = df[(df["id"] != "") & (df["Feature"] != "")]
    return df


def build_packets(
    source_path: Path,
    output_dir: Path,
    dataset_name: str | None = None,
) -> list[PacketSummary]:
    """Build independent source packets and return their summaries."""
    df = read_long_table(source_path)
    output_dir.mkdir(parents=True, exist_ok=True)

    dataset = dataset_name or source_path.stem
    summaries: list[PacketSummary] = []

    for source_case_id, group in df.groupby("id", sort=False):
        fields = _collapse_case_fields(group)
        patient_id = fields.get("住院号") or str(source_case_id)
        packet_text, summary = format_packet(
            dataset_name=dataset,
            source_case_id=str(source_case_id),
            patient_id=patient_id,
            fields=fields,
        )
        file_name = f"case_{_safe_name(source_case_id)}_patient_{_safe_name(patient_id)}_input.txt"
        output_path = output_dir / file_name
        output_path.write_text(packet_text, encoding="utf-8")
        summary.output_file = str(output_path)
        summaries.append(summary)

    summary_payload = {
        "source_path": str(source_path),
        "dataset_name": dataset,
        "case_count": len(summaries),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "case_mode": "independent_single_visit",
        "excluded_field_policy": "decision_outcome_fields_removed_without_field_names",
        "summaries": [asdict(item) for item in summaries],
    }
    (output_dir / "source_packet_manifest.json").write_text(
        json.dumps(summary_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return summaries


def format_packet(
    dataset_name: str,
    source_case_id: str,
    patient_id: str,
    fields: dict[str, str],
) -> tuple[str, PacketSummary]:
    """Format one case as a Markdown packet."""
    present_fields = [field for field in PRIMARY_FIELD_ORDER if field in fields]
    extra_fields = [
        field
        for field in fields
        if field not in PRIMARY_FIELD_ORDER and field not in DECISION_OUTCOME_FIELDS
    ]
    excluded_count = sum(1 for field in DECISION_OUTCOME_FIELDS if field in fields)
    brain_mri_text = fields.get("头部MRI", "")
    brain_mri_present = bool(brain_mri_text)
    brain_mri_has_size_pattern = bool(MRI_SIZE_PATTERN.search(brain_mri_text))

    lines = [
        "# MDT Patient Input - Independent Case",
        "",
        "## Source Metadata",
        f"- source_dataset: {dataset_name}",
        f"- source_case_id: {source_case_id}",
        f"- patient_id: {patient_id}",
        "- case_mode: independent_single_visit",
        "- preprocessing_policy: field_preserving_no_clinical_extraction",
        "",
        "## Source Field Inventory",
        f"- present_fields: {_join_or_none(present_fields + extra_fields)}",
        f"- unavailable_common_fields: {_join_or_none(_missing_common_fields(fields))}",
    ]

    lines.extend(["", "## Original Clinical Source Fields"])
    for field in _ordered_fields(fields):
        lines.extend(["", f"### {field}", fields[field]])

    summary = PacketSummary(
        source_case_id=source_case_id,
        patient_id=patient_id,
        output_file="",
        present_fields=present_fields + extra_fields,
        unknown_fields=extra_fields,
        excluded_decision_outcome_field_count=excluded_count,
        brain_mri_present=brain_mri_present,
        brain_mri_has_size_pattern=brain_mri_has_size_pattern,
    )
    return "\n".join(lines).rstrip() + "\n", summary


def _collapse_case_fields(group: pd.DataFrame) -> dict[str, str]:
    fields: dict[str, str] = {}
    for _, row in group.iterrows():
        feature = _cell_to_text(row["Feature"])
        value = _cell_to_text(row["Value"])
        if not feature or not value:
            continue
        if feature in fields:
            fields[feature] = f"{fields[feature]}\n\n{value}"
        else:
            fields[feature] = value
    return fields


def _ordered_fields(fields: dict[str, str]) -> Iterable[str]:
    emitted: set[str] = set()
    for field in PRIMARY_FIELD_ORDER:
        if field in fields:
            emitted.add(field)
            yield field

    for field in fields:
        if field in emitted:
            continue
        if field in DECISION_OUTCOME_FIELDS:
            continue
        emitted.add(field)
        yield field


def _missing_common_fields(fields: dict[str, str]) -> list[str]:
    common = ["住院号", "入院时间", "年龄", "性别", "主诉", "现病史", "既往史", "头部MRI"]
    return [field for field in common if field not in fields]


def _join_or_none(items: list[str]) -> str:
    return ", ".join(items) if items else "none"


def _cell_to_text(value: object) -> str:
    if pd.isna(value):
        return ""
    text = str(value).strip()
    if text.endswith(".0") and text[:-2].isdigit():
        return text[:-2]
    return text


def _safe_name(value: object) -> str:
    text = _cell_to_text(value)
    text = re.sub(r"\s+", "_", text)
    text = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]", "_", text)
    return text.strip("_") or "unknown"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build field-preserving independent MDT input packets from an A:D long-table Excel file."
    )
    parser.add_argument("--source", required=True, help="Source Excel file path")
    parser.add_argument("--output-dir", required=True, help="Directory for generated packet files")
    parser.add_argument("--dataset-name", help="Dataset label written into packet metadata")
    args = parser.parse_args()

    summaries = build_packets(
        source_path=Path(args.source),
        output_dir=Path(args.output_dir),
        dataset_name=args.dataset_name,
    )
    print(f"Generated {len(summaries)} independent source packet(s) in {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
