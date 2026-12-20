from __future__ import annotations

import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Annotated, Literal, get_args

from pydantic import Field, model_validator

from mdt_v10.dates import latest_date
from mdt_v10.models import EvidenceItem, StrictModel
from mdt_v10.pipeline import atomic_write_text

from ..evidence import EvidenceRegistry
from ..models import NonEmpty
from ..transport import decode_json, fingerprint
from .schema import SHA256

Split = Literal['DEV_EVOLUTION', 'VAL_GATE', 'TEST_HELD_OUT', 'TEST_TEMPORAL']
CORE_SPLITS = ('DEV_EVOLUTION', 'VAL_GATE', 'TEST_HELD_OUT')
SPLITS = CORE_SPLITS
ALL_SPLITS = get_args(Split)
RATIOS = (0.4, 0.3, 0.3)
CaseID = Annotated[str, Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$')]
PRIMARY = re.compile(r'^\s*(?:原发癌种|原发肿瘤|primary cancer)\s*[:：]\s*(\S[^\r\n]*)', re.MULTILINE | re.IGNORECASE)


def read_json(path):
    try:
        return decode_json(path.read_bytes())
    except (ValueError, OSError, RecursionError) as exc:
        raise RuntimeError(f'invalid or unavailable JSON: {path.name}') from exc


def write_json(path, value):
    if isinstance(value, StrictModel):
        value = value.model_dump(mode='json')
    atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def sealed(model, field, **content):
    record = model(**content, **{field: '0' * 64})
    return record.model_copy(update={field: fingerprint(record.model_dump(mode='json', exclude={field}))})


def verify_seal(record, field):
    if getattr(record, field) != fingerprint(record.model_dump(mode='json', exclude={field})):
        raise RuntimeError(f'{field} mismatch')


class CaseMetadata(StrictModel):
    case_id: CaseID | None = None
    patient_id: NonEmpty | None = None
    primary_cancer: NonEmpty | None = None
    complexity: NonEmpty | None = None


class CohortCase(StrictModel):
    case_id: CaseID
    source: NonEmpty
    input_sha256: SHA256
    patient_sha256: SHA256 | None
    primary_cancer: NonEmpty
    complexity: NonEmpty
    split: Split


class CohortManifest(StrictModel):
    seed: int
    frozen: Literal[True] = True
    cases: list[CohortCase] = Field(min_length=3)
    manifest_sha256: SHA256

    @model_validator(mode='after')
    def disjoint(self):
        for field in ('case_id', 'source', 'input_sha256'):
            if len({getattr(case, field) for case in self.cases}) != len(self.cases):
                raise ValueError(f'duplicate {field} in cohort')
        owners = {}
        for case in self.cases:
            if case.patient_sha256 and owners.setdefault(case.patient_sha256, case.split) != case.split:
                raise ValueError('a patient appears in multiple splits')
        if not set(CORE_SPLITS) <= {case.split for case in self.cases}:
            raise ValueError('all three core splits require at least one case')
        return self

    def select(self, split):
        return [case for case in self.cases if case.split == split]


def load_manifest(path):
    manifest = CohortManifest.model_validate(read_json(path))
    verify_seal(manifest, 'manifest_sha256')
    return manifest


def source_path(root, relative):
    path = Path(relative)
    resolved = (root / path).resolve()
    if path.is_absolute() or '..' in path.parts or not resolved.is_relative_to(root.resolve()):
        raise RuntimeError('case source must be inside the authorized case directory')
    return resolved


def read_case(root, case):
    data = source_path(root, case.source).read_bytes()
    if sha256(data) != case.input_sha256:
        raise RuntimeError(f'original input hash mismatch: {case.case_id}')
    return data


def split_sizes(total):
    quotas = [total * ratio for ratio in RATIOS]
    sizes = [int(quota) for quota in quotas]
    order = sorted(range(len(SPLITS)), key=lambda i: (-(quotas[i] - sizes[i]), i))
    for index in order[:total - sum(sizes)]:
        sizes[index] += 1
    return sizes


def stratified_split(rows, seed):
    groups = defaultdict(list)
    for row in rows:
        groups[row['patient_sha256'] or row['input_sha256']].append(row)
    if len(groups) < len(SPLITS):
        raise RuntimeError('a three-way split requires at least three disjoint patient groups')
    strata = Counter((row['primary_cancer'], row['complexity']) for row in rows)
    targets = split_sizes(len(rows))
    remaining = targets[:]
    counts = [Counter() for _ in SPLITS]
    partitions = [[] for _ in SPLITS]
    groups = list(groups.values())
    random.Random(seed).shuffle(groups)
    groups.sort(key=lambda group: (-len(group), min(
        strata[(row['primary_cancer'], row['complexity'])] for row in group)))
    for index, group in enumerate(groups):
        profile = Counter((row['primary_cancer'], row['complexity']) for row in group)
        empty = [i for i, partition in enumerate(partitions) if not partition]
        options = empty if len(groups) - index == len(empty) else list(range(len(SPLITS)))
        fitting = [i for i in options if remaining[i] >= len(group)]

        def priority(i):
            balance = sum(amount * (strata[key] * RATIOS[i] - counts[i][key]) / strata[key]
                          for key, amount in profile.items())
            return balance, remaining[i] / max(targets[i], 1), -i

        choice = max(fitting or options, key=priority)
        counts[choice].update(profile)
        remaining[choice] -= len(group)
        partitions[choice].extend(group)
    return sorted((CohortCase(**row, split=split) for split, group in zip(SPLITS, partitions, strict=True)
                   for row in group), key=lambda case: case.case_id)


def build_split(case_dir, *, seed, metadata=None):
    metadata = read_json(metadata) if metadata is not None else {}
    paths = sorted(case_dir.rglob('*.txt'))
    sources = {path.relative_to(case_dir).as_posix() for path in paths}
    if not isinstance(metadata, dict) or metadata.keys() - sources:
        raise RuntimeError('metadata keys must be relative paths of authorized UTF-8 .txt cases')
    rows, lengths = [], []
    for path in paths:
        relative = path.relative_to(case_dir).as_posix()
        data = source_path(case_dir, relative).read_bytes()
        text = data.decode('utf-8')
        if not text.strip():
            raise RuntimeError('cohort contains an empty original case')
        meta = CaseMetadata.model_validate(metadata.get(relative, {}))
        digest = sha256(data)
        primary = PRIMARY.search(text)
        rows.append(dict(case_id=meta.case_id or f'case-{digest[:16]}', source=relative, input_sha256=digest,
                         patient_sha256=sha256(meta.patient_id.strip().encode()) if meta.patient_id else None,
                         primary_cancer=meta.primary_cancer or (primary[1].strip().casefold() if primary else 'unknown'),
                         complexity=meta.complexity))
        lengths.append(len(text))
    ordered = sorted(lengths)
    for row, length in zip(rows, lengths, strict=True):
        if row['complexity'] is None:
            row['complexity'] = ('short' if length <= ordered[len(ordered) // 3] else
                                 'long' if length > ordered[2 * len(ordered) // 3] else 'medium')
    cases = stratified_split(rows, seed)
    return sealed(CohortManifest, 'manifest_sha256', seed=seed, cases=cases)


class FrozenEvidence(StrictModel):
    input_sha256: SHA256
    clinical_as_of: str | None = None
    knowledge_cutoff: str | None = None
    evidence: list[EvidenceItem]
    snapshot_sha256: SHA256

    @model_validator(mode='after')
    def validate_sources(self):
        EvidenceRegistry().restore(self.evidence)
        for boundary in (self.clinical_as_of, self.knowledge_cutoff):
            if boundary is not None and date.fromisoformat(boundary).isoformat() != boundary:
                raise ValueError('time boundaries must use YYYY-MM-DD')
        cutoff = latest_date(self.knowledge_cutoff)
        if cutoff and any((latest_date(item.publication_date) or date.max) > cutoff for item in self.evidence):
            raise ValueError('frozen evidence has an unknown date or exceeds the knowledge cutoff')
        return self


def load_evidence(root, case):
    snapshot = FrozenEvidence.model_validate(read_json(root / f'{case.input_sha256}.json'))
    verify_seal(snapshot, 'snapshot_sha256')
    if snapshot.input_sha256 != case.input_sha256:
        raise RuntimeError('frozen evidence was bound to a different original input')
    return snapshot
