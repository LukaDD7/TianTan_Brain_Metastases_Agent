#!/usr/bin/env python3
"""
Build the locked V10.3 Modern-Era Formal Cohort (2020-2025) from private/bm_cohort_v10_3_pool.

Design:
- Excludes non-confirmed BM edge cases (requiring explicit BM/转移癌/转移瘤 mention in pre-decision or held-out docs).
- Restricts to modern targeted/ADC/SRS era (index_year >= 2020).
- Splits 2020-2023 into patient-disjoint, stratified DEV_EVOLUTION (60), VAL_GATE (40), TEST_HELD_OUT (remaining 99).
- Seals 2024-2025 as TEST_TEMPORAL (77) for temporal drift & guideline/drug-evolution evaluation.
- Produces a CohortManifest sealed with manifest_sha256 (100% compatible with mdt_v10_multi.memory.cohort)
  plus copied UTF-8 .txt cases under private/v10_3_formal_cohort/cases_txt/ and provenance summary.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import shutil
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from mdt_v10_multi.memory.cohort import CohortCase, CohortManifest, sealed, verify_seal, write_json

DEFAULT_POOL_DIR = REPO_ROOT / "private/bm_cohort_v10_3_pool"
DEFAULT_OUT_DIR = REPO_ROOT / "private/v10_3_formal_cohort"

BM_CONFIRM_RE = re.compile(
    r"脑转移|颅内转移|脑膜转移|软脑膜转移|转移性脑肿瘤|颅内多发转移|考虑转移瘤|转移瘤可能|转移癌|转移性.*癌|脑实质转移"
)
PRIMARY_RULES = [
    ("lung", re.compile(r"肺癌|肺腺癌|肺鳞癌|小细胞肺癌|非小细胞肺癌|NSCLC|SCLC")),
    ("breast", re.compile(r"乳腺癌|乳癌")),
    ("gi", re.compile(r"结肠癌|直肠癌|胃癌|食管癌|肝癌|胰腺癌|消化道")),
    ("renal_melanoma", re.compile(r"肾癌|肾透明细胞癌|黑色素瘤")),
]
COMPLEX_RE = re.compile(r"EGFR|ALK|ROS1|HER2|KRAS|BRAF|MET|RET|NGS|基因检测|放疗|伽[马玛]刀|WBRT|SRS|奥希替尼|阿美替尼|阿来替尼|曲妥珠|贝伐珠", re.I)


def detect_primary(text: str) -> str:
    for label, rx in PRIMARY_RULES:
        if rx.search(text):
            return label
    return "other_or_unknown"


def stratified_fixed_split(rows: list[dict], targets: dict[str, int], seed: int) -> dict[str, list[dict]]:
    """Deterministic stratified allocation into fixed-size patient-disjoint splits."""
    rng = random.Random(seed)
    by_stratum: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in rows:
        by_stratum[(row["primary_cancer"], row["complexity"])].append(row)
    for key in by_stratum:
        by_stratum[key].sort(key=lambda r: r["case_id"])
        rng.shuffle(by_stratum[key])

    total = len(rows)
    assert sum(targets.values()) == total, f"targets sum {sum(targets.values())} != {total}"
    splits = list(targets.keys())
    ratios = {sp: targets[sp] / total for sp in splits}
    remaining = dict(targets)
    stratum_counts = {sp: Counter() for sp in splits}
    assigned: dict[str, list[dict]] = {sp: [] for sp in splits}

    # Process rarest strata first for optimal balance
    ordered_strata = sorted(by_stratum.keys(), key=lambda k: (len(by_stratum[k]), k))
    strata_totals = {k: len(v) for k, v in by_stratum.items()}
    for skey in ordered_strata:
        for row in by_stratum[skey]:
            fitting = [sp for sp in splits if remaining[sp] > 0]
            choice = max(
                fitting,
                key=lambda sp: (
                    (strata_totals[skey] * ratios[sp] - stratum_counts[sp][skey]) / strata_totals[skey],
                    remaining[sp] / max(targets[sp], 1),
                    -splits.index(sp),
                ),
            )
            assigned[choice].append(row)
            stratum_counts[choice][skey] += 1
            remaining[choice] -= 1
    return assigned


def build_formal_cohort(
    pool_dir: Path,
    out_dir: Path,
    *,
    dev_n: int = 60,
    val_n: int = 40,
    min_year: int = 2020,
    temporal_start_year: int = 2024,
    seed: int = 20261220,
) -> dict:
    pool_manifest = json.loads((pool_dir / "cohort_split_manifest.json").read_text(encoding="utf-8"))
    all_pool_cases = [c for lst in pool_manifest["splits"].values() for c in lst]
    txt_src_dir = pool_dir / "v10_2_txt_cases"

    out_dir.mkdir(parents=True, exist_ok=True)
    txt_out_dir = out_dir / "cases_txt"
    txt_out_dir.mkdir(parents=True, exist_ok=True)

    core_rows = []
    temporal_rows = []
    excluded_non_bm = []
    excluded_pre_era = []

    for c in all_pool_cases:
        cid = c["case_id"]
        yr = int(c["index_year"])
        if yr < min_year:
            excluded_pre_era.append({"case_id": cid, "index_year": yr})
            continue
        cdir = pool_dir / "cases" / cid
        inp = json.loads((cdir / "mdt_input.json").read_text(encoding="utf-8"))
        ref = json.loads((cdir / "held_out_reference.json").read_text(encoding="utf-8"))
        pre_txt = "\n".join(
            [d["text"] for d in inp["pre_decision_clinical_docs"]]
            + [r["text"] for r in inp["pre_decision_imaging_reports"]]
        )
        all_txt = pre_txt + "\n" + "\n".join(
            [d["text"] for d in ref["held_out_clinical_docs"]]
            + [r["text"] for r in ref["post_index_imaging_reports"]]
        )
        if not BM_CONFIRM_RE.search(all_txt):
            excluded_non_bm.append({"case_id": cid, "index_year": yr})
            continue

        txt_path = txt_src_dir / f"{cid}.txt"
        raw_bytes = txt_path.read_bytes()
        txt_sha = hashlib.sha256(raw_bytes).hexdigest()
        shutil.copy2(txt_path, txt_out_dir / f"{cid}.txt")

        depts = c["source_departments"]
        is_multi_dept = len(depts) >= 2
        has_complex_clinical = bool(COMPLEX_RE.search(pre_txt))
        complexity = "high" if (is_multi_dept or has_complex_clinical) else "standard"

        row = {
            "case_id": cid,
            "source": f"{cid}.txt",
            "input_sha256": txt_sha,
            "patient_sha256": hashlib.sha256(f"TTBM_V10_3_PT::{cid}".encode("utf-8")).hexdigest(),
            "primary_cancer": detect_primary(all_txt),
            "complexity": complexity,
            "index_year": yr,
            "clinical_as_of": inp["clinical_as_of"],
            "source_departments": depts,
        }
        if yr < temporal_start_year:
            core_rows.append(row)
        else:
            temporal_rows.append(row)

    test_held_out_n = len(core_rows) - dev_n - val_n
    assert test_held_out_n >= 1, f"Not enough core cases ({len(core_rows)}) for DEV={dev_n}, VAL={val_n}"
    assigned_core = stratified_fixed_split(
        core_rows,
        {"DEV_EVOLUTION": dev_n, "VAL_GATE": val_n, "TEST_HELD_OUT": test_held_out_n},
        seed=seed,
    )

    cohort_cases: list[CohortCase] = []
    split_metadata: dict[str, list[dict]] = defaultdict(list)
    for sp in ("DEV_EVOLUTION", "VAL_GATE", "TEST_HELD_OUT"):
        for row in assigned_core[sp]:
            cohort_cases.append(CohortCase(
                case_id=row["case_id"],
                source=row["source"],
                input_sha256=row["input_sha256"],
                patient_sha256=row["patient_sha256"],
                primary_cancer=row["primary_cancer"],
                complexity=row["complexity"],
                split=sp,
            ))
            split_metadata[sp].append(row)
    for row in sorted(temporal_rows, key=lambda r: r["case_id"]):
        cohort_cases.append(CohortCase(
            case_id=row["case_id"],
            source=row["source"],
            input_sha256=row["input_sha256"],
            patient_sha256=row["patient_sha256"],
            primary_cancer=row["primary_cancer"],
            complexity=row["complexity"],
            split="TEST_TEMPORAL",
        ))
        split_metadata["TEST_TEMPORAL"].append(row)

    cohort_cases.sort(key=lambda c: c.case_id)
    manifest = sealed(CohortManifest, "manifest_sha256", seed=seed, cases=cohort_cases)
    verify_seal(manifest, "manifest_sha256")
    write_json(out_dir / "cohort_split_manifest.json", manifest)

    summary = {
        "schema_version": "ttbm_v10_3_formal_cohort_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "seed": seed,
        "manifest_sha256": manifest.manifest_sha256,
        "min_year": min_year,
        "temporal_start_year": temporal_start_year,
        "total_locked_cases": len(cohort_cases),
        "excluded_pre_era_count": len(excluded_pre_era),
        "excluded_non_bm_count": len(excluded_non_bm),
        "excluded_non_bm_cases": excluded_non_bm,
        "split_counts": {sp: len(split_metadata[sp]) for sp in ("DEV_EVOLUTION", "VAL_GATE", "TEST_HELD_OUT", "TEST_TEMPORAL")},
        "split_profiles": {
            sp: {
                "count": len(rows),
                "years": dict(sorted(Counter(str(r["index_year"]) for r in rows).items())),
                "primary_cancer": dict(Counter(r["primary_cancer"] for r in rows).most_common()),
                "complexity": dict(Counter(r["complexity"] for r in rows).most_common()),
                "departments": dict(Counter("+".join(r["source_departments"]) for r in rows).most_common()),
            }
            for sp, rows in split_metadata.items()
        },
    }
    write_json(out_dir / "cohort_lock_summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description="Build locked V10.3 modern-era BM formal cohort")
    parser.add_argument("--pool-dir", type=Path, default=DEFAULT_POOL_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--dev-n", type=int, default=60)
    parser.add_argument("--val-n", type=int, default=40)
    parser.add_argument("--seed", type=int, default=20261220)
    args = parser.parse_args()
    summary = build_formal_cohort(args.pool_dir, args.out_dir, dev_n=args.dev_n, val_n=args.val_n, seed=args.seed)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
