"""One structure retry, with typed replacements relative to the actual first answer."""
from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field, TypeAdapter, ValidationError, create_model

from mdt_v10.llm import OutputValidationError
from mdt_v10.models import StrictModel

from .models import ClinicalRoles, IsolatedItem, Procedure


@dataclass(frozen=True)
class Problem:
    path: tuple
    reason: str
    annotation: Any = str
    isolate: tuple | None = None


class LocalError(OutputValidationError):
    def __init__(self, *problems):
        self.problems = problems
        super().__init__(' | '.join(f'{location(p.path)}: {p.reason}' for p in problems))


def location(path):
    return '/'.join(map(str, path))


def at(value, path):
    for key in path:
        value = value[key]
    return value


def contains_object(value):
    return isinstance(value, dict) or isinstance(value, list) and any(contains_object(item) for item in value)


def check_submission_identity(value):
    if isinstance(value, dict):
        if {'run_id', 'execution_id', 'input_sha256', 'draft_sha256'}.intersection(value):
            raise OutputValidationError('submission contains an unexpected execution identity')
        for child in value.values():
            check_submission_identity(child)
    elif isinstance(value, list):
        for child in value:
            check_submission_identity(child)


def check_error_shape(exc):
    for error in exc.errors(include_url=False):
        kind = error['type']
        if kind == 'extra_forbidden' or (kind.endswith('_type') or kind in ('literal_error', 'enum')) and contains_object(error.get('input')):
            raise OutputValidationError('unexpected object or fields in candidate; regenerate within the role schema') from exc


def json_object(value):
    if isinstance(value, BaseModel):
        value = value.model_dump(mode='json')
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise OutputValidationError('invalid JSON; regenerate the complete candidate') from exc
    if not isinstance(value, dict):
        raise OutputValidationError('expected a complete JSON object')
    return value


class Repair:
    def __init__(self, original, issues):
        self.original = deepcopy(original)
        self.issues = issues
        self.applied_fields = []
        fields = {f'edit_{i}': (p.annotation, Field(description=f'{location(p.path)} — {p.reason}'))
                  for i, p in enumerate(issues, 1)}
        self.schema = create_model('FieldCorrections', __base__=StrictModel, **fields)

    def prompt(self, original_prompt):
        request = {'previous_candidate': self.original, 'allowed_fields': {
            f'edit_{i}': {'location': list(p.path), 'reason': p.reason} for i, p in enumerate(self.issues, 1)}}
        return (original_prompt + '\n\n仅修复下列字段。原稿的其余内容由程序保留。'
                '根据本次来源填写相应替换值。\n' + json.dumps(request, ensure_ascii=False, separators=(',', ':')))

    def apply(self, raw):
        self.schema.model_validate(raw)
        candidate = deepcopy(self.original)
        for i, p in enumerate(self.issues, 1):
            at(candidate, p.path[:-1])[p.path[-1]] = deepcopy(raw[f'edit_{i}'])
        self.applied_fields = [list(p.path) for p in self.issues]
        return candidate

    def valid_edits(self, raw):
        candidate = deepcopy(self.original)
        if raw.keys() - self.schema.model_fields.keys():
            return candidate
        for i, issue in enumerate(self.issues, 1):
            key = f'edit_{i}'
            if key not in raw:
                continue
            field = TypeAdapter(issue.annotation)
            try:
                field.validate_python(raw[key])
            except ValidationError:
                continue
            at(candidate, issue.path[:-1])[issue.path[-1]] = deepcopy(raw[key])
            self.applied_fields.append(list(issue.path))
        return candidate


class CandidateRecovery:
    def __init__(self, stage, schema, refs, payload, guard, validate, before_request=None):
        self.stage, self.schema, self.refs = stage, schema, refs
        self.payload, self.guard, self.validate = payload, guard, validate
        self.original = self.accepted_input = None
        self.isolated = []
        self.patch_error = None
        self.before_request = before_request
        self.repair = None
        self.findings = {row['finding_id']: i for i, row in enumerate(
            payload.get('prior_findings', payload.get('findings', [])))}
        self.rx = {row['id'] for row in payload.get('pharmacy_targets', [])}

    def _decode(self, candidate):
        value = deepcopy(candidate)
        problems = []

        def bind(row, key, prefix, namespace, *, isolate=None):
            if not isinstance(row, dict) or key not in row:
                return
            token = row[key]
            path = self.refs.by_id.get(token) if isinstance(token, str) else None
            valid = path is not None
            if namespace == 'S':
                valid = valid and path.startswith('specialists/')
                if valid:
                    parts = path.split('/')
                    active = {run.record.role for run in self.refs.specialists if run.opinion
                              and run.record.execution_status == 'completed'}
                    valid = parts[1] in active and (row.get('disposition') not in ('correct', 'decline') or len(parts) > 2)
            elif namespace == 'RX':
                valid = valid and token in self.rx
            else:
                valid = valid and not token.startswith('RX')
            if valid:
                row[key] = path
            else:
                problems.append(Problem((*prefix, key), f'use the exact {namespace} ID attached to the relevant item in this request',
                                        str, isolate))

        def finding_ids(row, name, old, prefix):
            if not isinstance(row, dict):
                return
            if old in row:
                raise OutputValidationError(f'use the supplied F IDs in {name}')
            if name not in row:
                return
            ids = row.pop(name)
            if contains_object(ids):
                raise OutputValidationError('finding references contain an unexpected object')
            if not isinstance(ids, list) or any(not isinstance(x, str) or x not in self.findings for x in ids) or len(set(ids)) != len(ids):
                problems.append(Problem((*prefix, name), 'use distinct supplied F identifiers', list[str]))
            else:
                row[old] = [self.findings[x] for x in ids]

        if self.stage in ClinicalRoles:
            value['role'] = self.stage
        if 'unresolved_items' in value:
            raise OutputValidationError('isolation records are assigned by runtime')
        action_field = 'proposed_actions' if self.stage in ClinicalRoles else 'actions'
        rows = value.get(action_field)
        for i, row in enumerate(rows if isinstance(rows, list) else []):
            path = (action_field, i)
            if self.stage == 'revise' and isinstance(row, dict):
                path += ('replacement',)
                row = row.get('replacement')
            if not isinstance(row, dict) or not isinstance(row.get('procedure'), dict):
                continue
            try:
                Procedure.model_validate(row['procedure'])
            except ValidationError as exc:
                for error in exc.errors(include_input=False):
                    name, = error['loc']
                    if name not in Procedure.model_fields:
                        raise OutputValidationError('unexpected procedure object field') from exc
                    problems.append(Problem((*path, 'procedure', name), error['msg'],
                        Procedure.model_fields[name].rebuild_annotation(), path if action_field == 'proposed_actions' else None))
        if self.stage in ('oncology_pharmacy', 'pharmacy_delta'):
            prefix = ('specialty_details', 'checks') if self.stage == 'oncology_pharmacy' else ('checks',)
            details = value.get('specialty_details', {}) if self.stage == 'oncology_pharmacy' else value
            checks = details.get('checks') if isinstance(details, dict) else None
            for i, check in enumerate(checks if isinstance(checks, list) else []):
                bind(check, 'target', (*prefix, i), 'RX', isolate=(*prefix, i))
        for key in ('specialist_dispositions', 'findings'):
            rows = value.get(key, [])
            for i, row in enumerate(rows if isinstance(rows, list) else []):
                path = (key, i)
                if self.stage == 'revise':
                    row = row.get('replacement') if isinstance(row, dict) else None
                    path += ('replacement',)
                isolated = (key, i) if self.stage == 'orchestrator' else None
                bind(row, 'target', path, 'S' if key == 'specialist_dispositions' else 'audit', isolate=isolated)
        if self.stage == 'revise':
            from .decision import DRAFT_SECTIONS
            for key in DRAFT_SECTIONS:
                edits = value.get(key, [])
                for i, edit in enumerate(edits if isinstance(edits, list) else []):
                    finding_ids(edit, 'finding_ids', 'finding_indices', (key, i))
            finding_ids(value, 'no_action_reason_finding_ids', 'no_action_reason_finding_indices', ())
        if self.stage == 're_review':
            finding_ids(value, 'resolved_finding_ids', 'resolved_prior_findings', ())
        if problems:
            # A local reference error must not hide out-of-contract fields in an item
            # before it is quoted to another model or handed to the independent auditor.
            try:
                self.schema.model_validate(value)
            except ValidationError as exc:
                check_error_shape(exc)
            raise LocalError(*problems)
        return value

    def _validated(self, candidate):
        decoded = self._decode(candidate)
        try:
            typed = self.schema.model_validate(decoded)
        except ValidationError as exc:
            check_error_shape(exc)
            problems = []
            for error in exc.errors(include_input=False, include_url=False):
                path = error['loc']
                # Use the schema of the item field. A bad list member never authorizes replacing its siblings.
                if not path or error['type'] == 'extra_forbidden':
                    raise
                scope = None
                if path[0] == 'specialty_details' and len(path) > 3 and isinstance(path[2], int):
                    container = self.schema.model_fields['specialty_details'].annotation
                    start = 1
                else:
                    container = self.schema
                    start = 0
                if len(path) < start + 3 or not isinstance(path[start + 1], int):
                    raise
                try:
                    row_type = container.model_fields[path[start]].annotation.__args__[0]
                    field = row_type.model_fields[path[start + 2]]
                    field_path = path[:start + 3]
                    if not isinstance(at(candidate, field_path[:-1]), dict):
                        raise TypeError
                except (KeyError, IndexError, AttributeError, TypeError):
                    raise exc
                if (path[start] in {'evidence_tasks', 'proposed_actions', 'specialist_dispositions', 'checks'}
                        and self.stage != 'revise' and not {'p_refs', 'e_refs'}.intersection(path)):
                    scope = field_path[:-1]
                issue = Problem(field_path, error['msg'], field.rebuild_annotation(), scope)
                if not any(p.path == issue.path for p in problems):
                    problems.append(issue)
            raise LocalError(*problems) from exc
        final = self.validate(typed)
        self.accepted_input = typed
        return final

    def submit(self, raw, *, repair=None, last=False):
        raw = json_object(raw)
        check_submission_identity(raw)
        if 'role' in raw and (repair or self.stage not in ClinicalRoles or raw['role'] != self.stage):
            raise OutputValidationError('wrong role for this submission')
        # Check even excluded or quarantinable fields before copying any of them into another request.
        self.guard(raw)
        candidate = raw
        if repair:
            try:
                candidate = repair.apply(raw)
            except ValidationError as exc:
                self.patch_error = '; '.join(f"{location(e['loc'])}: {e['msg']}" for e in exc.errors(include_input=False))
                candidate = repair.valid_edits(raw)
        self.original = candidate
        self.guard(candidate)
        try:
            result = self._validated(candidate)
        except LocalError as exc:
            if last and all(p.isolate for p in exc.problems):
                return self._isolate(candidate, exc.problems)
            if not last:
                self.repair = Repair(candidate, exc.problems)
            raise
        return result

    def _isolate(self, candidate, problems):
        removed = {}
        while True:
            locations = {}
            for p in problems:
                if p.isolate is None:
                    raise LocalError(*problems)
                parent, index = p.isolate[:-1], p.isolate[-1]
                available = [i for i in range(len(at(candidate, parent))) if (*parent, i) not in removed]
                original = (*parent, available[index])
                locations.setdefault(original, []).append(p.reason)
            removed.update(locations)
            remaining = deepcopy(candidate)
            for path in sorted(removed, reverse=True):
                at(remaining, path[:-1]).pop(path[-1])
            try:
                result = self._validated(remaining)
            except LocalError as exc:
                # Validators run in order. Each pass removes at least one distinct original row.
                problems = exc.problems
                continue
            self.isolated = [IsolatedItem(stage=self.stage, location=location(path),
                reason=' | '.join(reasons), submitted_json=json.dumps(at(candidate, path), ensure_ascii=False))
                for path, reasons in sorted(removed.items())]
            return result
