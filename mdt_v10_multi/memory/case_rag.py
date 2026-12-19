from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path

from mdt_v10.models import StrictModel

from .cohort import load_manifest, read_case, read_json, sealed, verify_seal
from .injector import normalized
from .schema import SHA256

TOP_K = 3
PASSAGE_CHARS = 1_200
SHINGLE_GAP = re.compile(r'[^\w]+', re.UNICODE)


class CaseRagIndex(StrictModel):
    case_root: Path
    manifest_path: Path
    manifest_sha256: SHA256
    dev_case_sha256s: list[SHA256]
    index_sha256: SHA256


def build_index(manifest_path, case_dir):
    manifest = load_manifest(manifest_path)
    dev = manifest.select('DEV_EVOLUTION')
    for case in dev:
        read_case(case_dir, case)
    return sealed(CaseRagIndex, 'index_sha256', case_root=case_dir.resolve(), manifest_path=manifest_path.resolve(),
                  manifest_sha256=manifest.manifest_sha256,
                  dev_case_sha256s=sorted(case.input_sha256 for case in dev))


def load_index(path):
    if path is None:
        raise RuntimeError('naive_case_rag requires --case-rag-index')
    index = CaseRagIndex.model_validate(read_json(path))
    verify_seal(index, 'index_sha256')
    manifest = load_manifest(index.manifest_path)
    if (manifest.manifest_sha256 != index.manifest_sha256
            or index.dev_case_sha256s != sorted(case.input_sha256 for case in manifest.select('DEV_EVOLUTION'))):
        raise RuntimeError('naive Case-RAG index differs from the frozen DEV_EVOLUTION split')
    return index, manifest


def features(text):
    text = SHINGLE_GAP.sub(' ', normalized(text))
    return Counter(text[i:i + 3] for i in range(max(len(text) - 2, 1)))


def cosine(left, right):
    numerator = sum(left[term] * count for term, count in right.items())
    denominator = math.sqrt(sum(n * n for n in left.values()) * sum(n * n for n in right.values()))
    return numerator / denominator if denominator else 0


def best_excerpt(text, query):
    return max((text[start:start + PASSAGE_CHARS]
                for start in range(0, len(text), PASSAGE_CHARS // 2)),
               key=lambda passage: cosine(query, features(passage)))


def retrieve(index, manifest, patient_text, input_sha256):
    current = next((case for case in manifest.cases if case.input_sha256 == input_sha256), None)
    query = features(patient_text)
    ranked = []
    for case in manifest.select('DEV_EVOLUTION'):
        if (case.input_sha256 == input_sha256
                or current and current.patient_sha256 and case.patient_sha256 == current.patient_sha256):
            continue
        text = read_case(index.case_root, case).decode('utf-8')
        ranked.append((cosine(query, features(text)), case, text))
    ranked.sort(key=lambda row: (-row[0], row[1].input_sha256))
    return [(case.input_sha256, best_excerpt(text, query)) for _, case, text in ranked[:TOP_K]]
