"""Recover typed fields relative to the preceding candidate and its original request."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import replace
from types import UnionType
from typing import Annotated, Union, get_args, get_origin

from annotated_types import MinLen
from jiter import from_json
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, create_model, model_validator
from typing_extensions import TypeAliasType

from mdt_v10.llm import OutputValidationError
from mdt_v10.models import StrictModel

from .fields import FOCUSED_JUDGMENT_ROLES, NARRATIVE_SCHEMA, TIMING, WireModel, WireNarrative
from .chair_assembly import (assemble_chair_draft, chair_binding, chair_binding_problems,
                             dependency_isolation_closure)
from .chair_schema import ChairDisposition, ChairNarrative, ChairSynthesis
from .semantic import bind_episode_date_spellings, documented_medication_names, treatment_episode_problems, validate_semantics
from .content import chair_content_problems, specialist_content_problems, stage_content_problems
from .contract import RequestContract, ActionKey, require_assessment_source, vocabulary
from .decision import DRAFT_SECTIONS
from .models import (ActionProposal, AssessmentItem, ClinicalRoles, DraftAssessment, EvidenceQuery, EvidenceTask, IsolatedItem, MDTAction, MDTDraft,
                     ObservationTiming, PatientFinding, PharmacyDetails, SPECIALTY_MODELS, TOOL_ARGUMENTS, TreatmentEpisode)
from .pharmacy import pharmacy_reference
from .scoped_revision import RevisionScope
from .transport import decode_json


def _json_object_without_duplicate_keys(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f'duplicate JSON object key: {key}')
        value[key] = item
    return value


from .validation import (LocalError, MemoryReferenceError, MOLECULAR_RESULT_RUNTIME_FIELDS,
                         MOLECULAR_STATUS_TEXT, Problem, memory_reference_paths,
                         action_reason_problem, bind_molecular_result_excerpt, decision_content_problem,
                         dependent_edit_problem, disposition_problems, location, molecular_result_problems,
                         pharmacy_check_problems, task_problems)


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


def check_error_shape(exc, errors=None):
    bad = []
    for error in exc.errors(include_url=False) if errors is None else errors:
        kind = error['type']
        if kind == 'extra_forbidden' or (kind.endswith('_type') or kind in ('literal_error', 'enum')) and contains_object(error.get('input')):
            bad.append(location(error['loc']) or 'root')
    if bad:
        detail = f" (offending paths: {', '.join(dict.fromkeys(bad))})"
        raise OutputValidationError('unexpected object or fields in candidate; regenerate within the role schema' + detail) from exc


def discard_legacy_field(row, key, model):
    value = row.pop(key)
    if contains_object(value):
        try:
            TypeAdapter(model.model_fields[key].rebuild_annotation()).validate_python(value)
        except ValidationError as exc:
            raise OutputValidationError('unexpected structure in an inapplicable field') from exc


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


def ordered_problems(issues):
    """One repair slot per distinct semantic unit. Preserve a non-isolatable diagnosis."""
    unique = {}
    for issue in issues:
        old = unique.get(issue.path)
        if old is None:
            unique[issue.path] = issue
        elif old != issue:
            reasons = list(dict.fromkeys((old.reason, issue.reason)))
            unique[issue.path] = replace(old, reason=' | '.join(reasons),
                                         isolate=old.isolate if old.isolate == issue.isolate else None)
    # Replacements own their child fields. Appends can accompany edits to existing items.
    return [unique[path] for path in sorted(unique)
            if not any(path[:i] in unique and not unique[path[:i]].dependent_rows
                       and not unique[path[:i]].append_only and (not unique[path[:i]].members
                       or path[i] in unique[path[:i]].members) for i in range(1, len(path)))]


def object_refs(value):
    if isinstance(value, dict):
        yield from value.get('p_refs', [])
        for child in value.values():
            yield from object_refs(child)
    elif isinstance(value, list):
        for item in value:
            yield from object_refs(item)


def leaf_paths(value, prefix=()):
    if isinstance(value, dict) and value:
        for key, child in value.items():
            yield from leaf_paths(child, (*prefix, key))
    elif isinstance(value, list) and value:
        for i, child in enumerate(value):
            yield from leaf_paths(child, (*prefix, i))
    else:
        yield list(prefix)


def model_type(annotation, raw=None):
    if isinstance(annotation, TypeAliasType):
        return model_type(annotation.__value__, raw)
    if get_origin(annotation) is Annotated:
        return model_type(get_args(annotation)[0], raw)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    if get_origin(annotation) not in (Union, UnionType):
        return None
    choices = [m for m in get_args(annotation) if isinstance(m, type) and issubclass(m, BaseModel)]
    if len(choices) == 1:
        return choices[0]
    if choices and isinstance(raw, dict):
        selected = next((m for m in choices if 'provider' in m.model_fields and
                         raw.get('provider') in get_args(m.model_fields['provider'].annotation)), None)
        if selected is not None:
            return selected
        if 'source_ref' in raw:
            return next((m for m in choices if 'source_ref' in m.model_fields), None)
        if any('adopt_judgment_key' in m.model_fields for m in choices):
            return next((m for m in choices
                         if ('adopt_judgment_key' in raw) == ('adopt_judgment_key' in m.model_fields)), None)
        remaining = [m for m in choices if 'source_ref' not in m.model_fields]
        if len(remaining) == 1:
            return remaining[0]
    return None


QUERY_SECTIONS = {'evidence_tasks': EvidenceTask, 'queries': EvidenceQuery}


def revision_status_replacement(path):
    return len(path) >= 3 and path[0] == 'current_status' and path[2] == 'replacement'


def typed_locations(schema, value, path=(), *, check_shape=False, repair_sources=False):
    """Walk fields in the branch selected by the submitted discriminator."""
    yield path, schema, value
    plain = schema
    while isinstance(plain, TypeAliasType) or get_origin(plain) is Annotated:
        plain = plain.__value__ if isinstance(plain, TypeAliasType) else get_args(plain)[0]
    if isinstance(value, list) and get_origin(plain) is list:
        item_type, = get_args(plain)
        for i, row in enumerate(value):
            yield from typed_locations(item_type, row, (*path, i), check_shape=check_shape,
                                       repair_sources=repair_sources)
    elif isinstance(value, dict):
        model = model_type(schema, value)
        if check_shape and len(path) == 2 and path[0] in QUERY_SECTIONS:
            if model is None or value.get('provider') not in get_args(model.model_fields['provider'].annotation):
                # A single offered branch cannot supply fields for a different provider.
                model = (QUERY_SECTIONS[path[0]] if value.keys() <= {'provider', 'query', 'role', 'p_refs'} else None)
        if check_shape and (model is None or value.keys() - model.model_fields.keys()):
            extra = sorted(value.keys() - model.model_fields.keys()) if model is not None else []
            where = location(path) or 'root'
            detail = f' (at {where}: unexpected keys {", ".join(extra)})' if extra else f' (at {where})'
            raise OutputValidationError('unexpected object or fields in candidate; regenerate within the role schema' + detail)
        if model:
            for name, field in model.model_fields.items():
                if (check_shape and name in ('p_refs', 'e_refs') and field.is_required() and not value.get(name)
                        and not repair_sources and not revision_status_replacement(path)
                        and any(isinstance(rule, MinLen) and rule.min_length > 0 for rule in field.metadata)):
                    raise OutputValidationError('required source is missing from submitted content')
                yield from typed_locations(field.rebuild_annotation(), value.get(name), (*path, name),
                                           check_shape=check_shape, repair_sources=repair_sources)
    elif check_shape and contains_object(value):
        raise OutputValidationError('unexpected nested object in candidate; regenerate within the role schema')


def list_rows(value, field):
    rows = value.get(field) if isinstance(value, dict) else None
    return enumerate(rows) if isinstance(rows, list) else ()


class Repair:
    def __init__(self, original, issues, *, revision_scope=None):
        self.original = deepcopy(original)
        self.issues = issues
        self.revision_scope = revision_scope
        self.attempted_fields = []
        self.applied_fields = []
        fields = {f'edit_{i}': (p.annotation, Field(description=p.reason))
                  for i, p in enumerate(issues, 1)}
        self.schema = create_model('FieldCorrections', __base__=WireModel, **fields)

    def prompt(self, original_prompt):
        instruction = ('\n\n本次工具仅接收 edit_*。查看每个 edit_* 在工具参数中的值类型及标记的字段。'
                       '若类型为字符串，值直接写这一字段的完整正文，例如 {"edit_1":"已取得复查影像，待核对原片。"}。'
                       '若类型为对象，按定义填写该对象的指定字段。替换列表时提交修改后的完整列表，追加时只提交新增条目。'
                       '引用、枚举、键和 null 按该字段允许值填写。其余内容由程序保留。\n')
        if self.revision_scope is not None:
            repairs = self.revision_scope.repair_view(self.original, self.issues)
            return (original_prompt + instruction
                    + json.dumps(repairs, ensure_ascii=False, separators=(',', ':')))
        marked = deepcopy(self.original)
        tasks = {}
        for i, issue in enumerate(self.issues, 1):
            whole_item = not issue.members and isinstance(issue.path[-1], int)
            parent = issue.path if issue.members or whole_item else issue.path[:-1]
            key = f'edit_{i}'
            marker = ['entire_item'] if whole_item else list(issue.members) or [issue.path[-1]]
            node = at(marked, parent)
            if whole_item and not isinstance(node, dict):
                node = {'value': node}
                at(marked, parent[:-1])[parent[-1]] = node
            node.setdefault('_repair', {})[key] = marker
            tasks[key] = {'section': issue.path[0], 'reason': issue.reason}
            if issue.append_only:
                tasks[key]['operation'] = 'append'
        request = {'previous_candidate': marked, 'allowed_fields': tasks}
        return (original_prompt + instruction
                + json.dumps(request, ensure_ascii=False, separators=(',', ':')))

    def note_attempt(self, raw):
        self.attempted_fields = []
        for key, value in raw.items():
            if key not in self.schema.model_fields:
                self.attempted_fields.append(['unexpected_repair_field', key])
                continue
            issue = self.issues[int(key[5:]) - 1]
            paths = [(*issue.path, member) for member in value] if issue.members and isinstance(value, dict) else [issue.path]
            self.attempted_fields.extend(list(path) for path in paths)

    def _merge(self, raw, *, partial):
        self.note_attempt(raw)
        self.applied_fields = []
        candidate = deepcopy(self.original)
        if raw.keys() - self.schema.model_fields.keys():
            raise OutputValidationError('repair contains fields outside its authorized scope')
        # Validate source presence per edit so an incomplete replacement cannot discard valid sibling edits.
        for _ in typed_locations(self.schema, raw, check_shape=True, repair_sources=True):
            pass
        if not partial:
            self.schema.model_validate(raw)
        for i, issue in enumerate(self.issues, 1):
            key = f'edit_{i}'
            if key not in raw:
                continue
            value = raw[key]
            if partial:
                try:
                    TypeAdapter(issue.annotation).validate_python(value)
                except ValidationError:
                    continue
            for path in issue.fields:
                parent, name = at(candidate, path[:-1]), path[-1]
                if issue.members and name not in value:
                    continue
                replacement = value[name] if issue.members else value
                if issue.dependent_rows or issue.append_only:
                    destination = parent.setdefault(name, [])
                    for replacement_edit in replacement:
                        self.applied_fields.append([*path, len(destination)])
                        destination.append(deepcopy(replacement_edit))
                # Preserve JSON types in the merge and receipt (Python considers 1 and True equal).
                elif ((isinstance(parent, dict) and name not in parent)
                      or json.dumps(parent[name], sort_keys=True) != json.dumps(replacement, sort_keys=True)):
                    parent[name] = deepcopy(replacement)
                    self.applied_fields.append(list(path))
        return candidate

    def apply(self, raw):
        return self._merge(raw, partial=False)

    def valid_edits(self, raw):
        return self._merge(raw, partial=True)


class TimingCorrection(WireModel):
    # Both fields must be explicitly supplied, including null / unknown.
    observation_date: str | None
    date_precision: ObservationTiming.model_fields['date_precision'].annotation

    @model_validator(mode='after')
    def check_date(self):
        return ObservationTiming.check_date(self)


class AssessmentSourceCorrection(AssessmentItem, WireModel):
    model_config = ConfigDict(json_schema_extra=require_assessment_source)


class CandidateRecovery:
    def __new__(cls, stage, schema, refs, payload, **kwargs):
        if cls is CandidateRecovery and stage == 'orchestrator' and schema is ChairSynthesis:
            return super().__new__(SemanticChairRecovery)
        return super().__new__(cls)

    def __init__(self, stage, schema, refs, payload, guard=None, validate=None, before_request=None, *,
                 focused=False, local_revision=False, historical_revision_context=None, grouped_molecular=False,
                 directed_sequence=None):
        self.stage, self.schema, self.refs = stage, schema, refs
        self.payload, self.guard, self.validate = payload, guard, validate
        self.submitted = self.accepted_input = self.merged = None
        self.original_candidate = None
        self.applied_repair_paths = set()
        self.detected = []
        self.final_fields = []
        self.isolated = []
        self.attempts = []
        self.memory_violations = []
        self.patch_error = None
        self.before_request = before_request
        self.repair = None
        self.focused = focused
        self.grouped_molecular = grouped_molecular
        self.revision_scope = (
            RevisionScope(payload, refs, historical_context=historical_revision_context) if local_revision else None
        )
        view = self.revision_scope.view if self.revision_scope is not None else None
        self.contract = RequestContract(stage, schema, refs, payload, focused=focused,
                                        revision_view=view, grouped_molecular=grouped_molecular,
                                        directed_sequence=directed_sequence)
        self.specialist_role = self.contract.specialist_role
        self.bind_episode_dates = focused and (
            stage == 'primary_oncology' or self.specialist_role == 'primary_oncology'
        )
        self.patient = {row['id']: row['text'] for row in payload['patient_spans'] if 'text' in row}
        self.evidence = {row['id']: row for row in payload['evidence']}
        self.findings = self.contract.findings
        self.action_mapping = {}
        self.normalizations = []

    @property
    def request_schema(self):
        return self.revision_scope.schema if self.revision_scope is not None else self.contract.schema

    def _deduplicate_sources(self, schema, raw):
        domains = {self.contract.domains['p_refs']: self.contract.patient,
                   self.contract.domains['e_refs']: self.contract.evidence}
        changes = []
        for path, annotation, refs in typed_locations(schema, raw):
            if not isinstance(refs, list) or len(refs) < 2:
                continue
            while get_origin(annotation) is Annotated:
                annotation = get_args(annotation)[0]
            if get_origin(annotation) is not list:
                continue
            allowed = domains.get(get_args(annotation)[0])
            if allowed is None or not all(isinstance(ref, str) and ref in allowed for ref in refs):
                continue
            distinct = list(dict.fromkeys(refs))
            if len(distinct) < len(refs):
                changes.append((path, distinct, len(refs) - len(distinct)))
        if not changes:
            return raw, 0
        normalized = deepcopy(raw)
        for path, distinct, _ in changes:
            at(normalized, path[:-1])[path[-1]] = distinct
        return normalized, sum(count for _, _, count in changes)

    def _semantic_input(self, candidate):
        """Narrow backwards-compatible spellings. Keep the authentic response in the receipt."""
        value = deepcopy(candidate)
        specialist = value if self.stage in ClinicalRoles else value.get('assessment')
        specialist_role = self.stage if self.stage in ClinicalRoles else self.specialist_role
        if specialist_role in SPECIALTY_MODELS and isinstance(specialist, dict) \
                and isinstance(specialist.get('specialty_details'), str):
            encoded_details = specialist['specialty_details']
            details_field = SPECIALTY_MODELS[specialist_role].model_fields.get('specialty_details')
            details_model = details_field.annotation if details_field is not None else None
            if isinstance(details_model, type) and issubclass(details_model, BaseModel):
                try:
                    parsed_details = json.loads(encoded_details, object_pairs_hook=_json_object_without_duplicate_keys)
                    details_model.model_validate(parsed_details)
                except (TypeError, ValueError, ValidationError):
                    pass
                else:
                    specialist['specialty_details'] = parsed_details
                    normalization = {
                        'path': (['specialty_details'] if self.stage in ClinicalRoles
                                 else ['assessment', 'specialty_details']),
                        'operation': 'json_object_string_to_schema_object',
                        'original_sha256': hashlib.sha256(encoded_details.encode('utf-8')).hexdigest(),
                    }
                    if normalization not in self.normalizations:
                        self.normalizations.append(normalization)
        if specialist_role and isinstance(specialist, dict):
            specialist.pop('role', None)  # submit already checked the claimed role
            if 'execution_status' in specialist:
                previous = specialist.pop('execution_status')
                if previous not in ('completed', 'not_applicable'):
                    raise OutputValidationError('unexpected specialist execution status')
                applicability = 'applicable' if previous == 'completed' else 'not_applicable'
                if specialist.setdefault('applicability', applicability) != applicability:
                    raise OutputValidationError('conflicting submitted specialty applicability')
        if self.contract.focused and specialist_role == 'molecular_pathology' and isinstance(specialist, dict):
            for _, row in list_rows(specialist.get('specialty_details'), 'results'):
                if isinstance(row, dict):
                    for field in MOLECULAR_RESULT_RUNTIME_FIELDS:
                        row.pop(field, None)
        for section, model in QUERY_SECTIONS.items():
            for _, task in list_rows(value, section):
                provider = task.get('provider') if isinstance(task, dict) else None
                if not isinstance(provider, str) or provider not in TOOL_ARGUMENTS:
                    continue
                for key in set().union(*TOOL_ARGUMENTS.values()) - TOOL_ARGUMENTS[provider]:
                    if key in task:
                        discard_legacy_field(task, key, model)
        field = 'proposed_actions' if self.stage in ClinicalRoles else 'actions'
        for _, row in list_rows(value, field):
            if isinstance(row, dict) and self.stage == 'revise':
                row = row.get('replacement')
            if not isinstance(row, dict):
                continue
            for name in ('pharmacy_match', 'pharmacy_review_status'):
                if name in row:
                    discard_legacy_field(row, name, MDTAction)
            if isinstance(row.get('procedure'), str) or 'pharmacy_procedure' in row:
                if isinstance(row.get('procedure'), dict):
                    raise OutputValidationError('use one procedure object for its name and risk')
                canonical = ActionProposal.legacy_surgical_scope(row)
                row['procedure'] = {'name': row.get('procedure'), 'pharmacy_risk': canonical.get('pharmacy_procedure')}
                row.pop('pharmacy_procedure', None)
        details = value.get('specialty_details', value)
        for _, check in list_rows(details, 'checks'):
            if not isinstance(check, dict) or not isinstance(check.get('target'), str):
                continue
            label, annotation = pharmacy_reference(check['target'], self.contract.rx)
            if annotation is not None:
                # The reference is explicit. Preserve the separate annotation as submitted.
                note = check.get('target_note')
                if note is None or isinstance(note, str):
                    check['target'] = label
                    check['target_note'] = (note + '\n' if note else '') + annotation
        return value

    def _hydrate_adoptions(self, value, problems):
        for section in ('current_status', 'timeline'):
            seen = set()
            for i, row in list_rows(value, section):
                reference = row.get('source_ref') if isinstance(row, dict) else None
                if not isinstance(reference, str):
                    continue
                original = self.contract.adoptions[section].get(reference)
                if original is None:
                    continue  # The request-local enum reports an invalid or stale reference.
                if reference in seen:
                    problems.append(Problem((section, i, 'source_ref'),
                                            'adopt each original item at most once in this section', str))
                seen.add(reference)
                if section == 'current_status':
                    value[section][i] = {'statement': original.statement, 'p_refs': list(original.p_refs),
                                         'e_refs': list(getattr(original, 'e_refs', []))}
                else:
                    value[section][i] = {name: getattr(original, name) for name in PatientFinding.model_fields}

    def _action_bindings(self, value, problems):
        contract = self.contract
        revision = self.stage == 'revise'
        aliases = dict(contract.actions)
        original_ids = set(aliases.values())
        next_number = max((int(a[1:]) for a in original_ids), default=0) + 1
        seen = set()
        unnamed = []
        actions = list(list_rows(value, 'actions'))
        archived = self.revision_scope is not None and self.revision_scope.archived_scope
        single_addition = (self.revision_scope is not None and not archived
                           and sum(isinstance(edit, dict) and edit.get('target_id') is None
                                   for _, edit in actions) == 1)
        for i, submitted in actions:
            if not isinstance(submitted, dict):
                continue
            target = submitted.get('target_id') if revision else None
            row = submitted.get('replacement') if revision else submitted
            path = ('actions', i, 'replacement') if revision else ('actions', i)
            if not isinstance(row, dict):
                if row is None and isinstance(target, str):
                    aliases.pop(target, None)
                continue
            if isinstance(target, str) and target in contract.actions:
                formal = contract.actions[target]
            else:
                formal = f'A{next_number}'
                next_number += 1
            row['action_id'] = formal
            alias = row.pop('action_key', None)
            if isinstance(alias, str):
                reserved = (self.revision_scope is not None and not archived and alias == 'new_actions'
                            and (not single_addition or target is not None))
                if alias in seen or alias in contract.actions or reserved:
                    problems.append(Problem((*path, 'action_key'), 'use a distinct semantic key for each action', ActionKey | None))
                else:
                    seen.add(alias)
                    aliases[alias] = formal
            elif not target:
                unnamed.append((*path, 'action_key'))
        self.action_mapping = aliases
        for section in ('sequence', 'decision_gaps'):
            for i, row in list_rows(value, section):
                if revision and isinstance(row, dict):
                    row = row.get('replacement')
                if not isinstance(row, dict):
                    continue
                ids = row.pop('action_refs', [])
                path = (section, i, 'replacement', 'action_refs') if revision else (section, i, 'action_refs')
                if (not isinstance(ids, list) or any(not isinstance(key, str) or key not in aliases for key in ids)
                        or archived and len(ids) != len(set(ids)) or section == 'sequence' and not ids):
                    if not aliases and not unnamed and not revision:
                        raise OutputValidationError('sequence requires a sourced decision in actions before it can refer to that decision')
                    if unnamed:
                        problems.extend(Problem(key, 'supply a short semantic key so the action can be linked', ActionKey)
                                        for key in unnamed)
                    link_type = vocabulary('LinkedAction', aliases) if not unnamed else ActionKey | contract.domains['existing_action']
                    problems.append(Problem(path, 'link distinct actions present in this submission; timing requires an action',
                                            list[link_type]))
                else:
                    row['action_ids'] = list(dict.fromkeys(aliases[key] for key in ids))

    def _decode(self, value):
        value = deepcopy(value)
        contract = self.contract
        problems = []

        def finding_ids(row, wire, stored, path):
            if wire not in row:
                return
            ids = row.pop(wire)
            if isinstance(ids, list) and all(isinstance(i, str) and i in self.findings for i in ids):
                if len(ids) == len(set(ids)):
                    row[stored] = [self.findings[i] for i in ids]
                else:
                    problems.append(Problem((*path, wire), 'use distinct original findings', list[contract.domains['findings']]))

        specialist = value if self.stage in ClinicalRoles else value.get('assessment')
        specialist_role = self.stage if self.stage in ClinicalRoles else self.specialist_role
        if specialist_role and isinstance(specialist, dict):
            specialist['role'] = specialist_role
            applicability = specialist.pop('applicability', 'applicable')
            if applicability in ('applicable', 'not_applicable'):
                specialist['execution_status'] = 'completed' if applicability == 'applicable' else 'not_applicable'
            if self.contract.focused and specialist_role == 'neurosurgery':
                specialist['specialty_details'] = {}
            if self.contract.grouped_molecular:
                specialist['specialty_details'] = {}
            if self.contract.focused and specialist_role == 'molecular_pathology':
                for _, row in list_rows(specialist, 'patient_findings'):
                    if not isinstance(row, dict) or row.get('statement') is not None:
                        continue
                    refs = row.get('p_refs')
                    if isinstance(refs, list) and refs and all(isinstance(ref, str) and ref in self.patient for ref in refs):
                        selected = set(refs)
                        row['p_refs'] = [ref for ref in self.patient if ref in selected]
                        row['statement'] = '\n'.join(self.patient[ref] for ref in row['p_refs'])
                        row['certainty'] = 'reported'
                for _, row in list_rows(specialist.get('specialty_details'), 'results'):
                    status = row.get('result_status') if isinstance(row, dict) else None
                    if isinstance(status, str) and status in MOLECULAR_STATUS_TEXT:
                        row['statement'] = MOLECULAR_STATUS_TEXT[status]
                        row['certainty'] = ('uncertain' if status in ('not_documented', 'uncertain', 'unavailable')
                                            else 'reported')
                        row['status_excerpt'] = bind_molecular_result_excerpt(row, self.patient)
        elif self.specialist_role:
            assessment = value.get('assessment')
            if isinstance(assessment, dict):
                assessment['role'] = self.specialist_role
                applicability = assessment.pop('applicability', 'applicable')
                if applicability in ('applicable', 'not_applicable'):
                    assessment['execution_status'] = (
                        'completed' if applicability == 'applicable' else 'not_applicable'
                    )
                if self.focused and self.specialist_role == 'neurosurgery':
                    assessment['specialty_details'] = {}
        if self.stage in ('oncology_pharmacy', 'pharmacy_delta') or specialist_role == 'oncology_pharmacy':
            details = (value.get('specialty_details', value) if self.stage in ('oncology_pharmacy', 'pharmacy_delta')
                       else specialist.get('specialty_details', {}))
            for _, check in list_rows(details, 'checks'):
                token = check.get('target') if isinstance(check, dict) else None
                if isinstance(token, str) and token in contract.rx:
                    check['target'] = contract.paths[token]
                elif self.stage == 'pharmacy_delta' and isinstance(check, dict):
                    # Validate identities on the wire before comparing canonical targets.
                    # An invalid wire label cannot collide with a valid sibling's bound ID.
                    check['target'] = None
        if self.stage == 'orchestrator':
            self._hydrate_adoptions(value, problems)
        if self.stage in ('orchestrator', 'revise'):
            self._action_bindings(value, problems)
        for key, allowed in [('specialist_dispositions', contract.specialist), ('findings', contract.audit)]:
            for i, row in list_rows(value, key):
                if self.stage == 'revise' and isinstance(row, dict):
                    row = row.get('replacement')
                token = row.get('target') if isinstance(row, dict) else None
                if isinstance(token, str) and token in allowed:
                    row['target'] = contract.paths[token]
        if self.stage == 'revise':
            from .decision import DRAFT_SECTIONS
            for field in DRAFT_SECTIONS:
                seen = set()
                originals = contract.originals.get(field, {})
                for i, edit in list_rows(value, field):
                    if not isinstance(edit, dict):
                        continue
                    token = edit.pop('target_id', None)
                    if token is None:
                        edit['index'] = None
                    elif isinstance(token, str) and token in originals:
                        edit['index'] = originals[token]
                        if token in seen:
                            problems.append(Problem((field,i,'target_id'), 'an original item can be edited only once'))
                        seen.add(token)
                        if field == 'sequence':
                            original = (self.revision_scope.items[token] if self.revision_scope is not None
                                        else self.payload['draft_to_revise']['sequence'][edit['index']])
                            replacement = edit.get('replacement')
                            can_retain = (original.get('directed') is True if self.revision_scope is None else
                                          not self.revision_scope.archived_scope
                                          or isinstance(replacement, dict)
                                          and replacement.get('statement') == original['statement'])
                            if (can_retain and isinstance(replacement, dict)
                                    and original.get('source_status') == 'unresolved'
                                    and not (replacement.get('p_refs') or replacement.get('e_refs'))):
                                # A changed step with no direct source remains unresolved.
                                replacement['source_status'] = 'unresolved'
                    finding_ids(edit, 'finding_ids', 'finding_indices', (field,i))
            finding_ids(value, 'no_action_reason_finding_ids', 'no_action_reason_finding_indices', ())
        if self.stage == 're_review':
            finding_ids(value, 'resolved_finding_ids', 'resolved_prior_findings', ())
        return value, problems

    def _observation_scope(self, candidate, path):
        # A spare observation on another subject cannot establish that losing this fact
        # is safe. Require a valid copy with the same content, date literal and sources.
        if len(path) != 2 or path[0] != 'patient_findings' or not isinstance(path[1], int):
            return None
        row = at(candidate, path)
        if not isinstance(row, dict) or not row.get('p_refs'):
            return None
        retained = {k: v for k, v in candidate.items() if k != 'patient_findings'}
        others = [r for i, r in enumerate(candidate['patient_findings']) if i != path[1]]
        if not others or set(row['p_refs']).intersection(object_refs(retained)):
            return None
        content = {k: v for k, v in row.items() if k != 'date_precision'}
        for other in others:
            if not isinstance(other, dict) or {k: v for k, v in other.items() if k != 'date_precision'} != content:
                continue
            try:
                PatientFinding.model_validate(other)
                return path
            except ValidationError:
                pass
        return None

    def _scope(self, path):
        if (self.stage == 'primary_oncology' and self.contract.focused and len(path) == 4
                and path[:2] == ('specialty_details', 'episodes')
                and path[3] in {'treatment_line', 'stop_reason', 'administration_dates_as_reported'}):
            return path[:3]
        if self.stage != 'revise' and not {'p_refs', 'e_refs'}.intersection(path):
            for i, part in enumerate(path[:-1]):
                if part in (*QUERY_SECTIONS, 'proposed_actions', 'specialist_dispositions', 'checks') and isinstance(path[i+1], int):
                    return path[:i+2]
        return None

    def _field_errors(self, exc, nodes, *, wire, errors=None):
        errors = exc.errors(include_url=False) if errors is None else errors
        check_error_shape(exc, errors)
        issues = []
        for error in errors:
            path, reason = error['loc'], error['msg']
            if not path:
                raise OutputValidationError(reason) from exc
            if path[0] in QUERY_SECTIONS and len(path) >= 2:
                if error['type'].startswith('union_tag_'):
                    if path[0] == 'evidence_tasks':
                        issues.append(Problem((*path, 'provider'), 'choose a provider for this task',
                                              EvidenceTask.model_fields['provider'].annotation, path))
                    else:
                        issues.append(Problem(path, 'Choose a provider and its matching search arguments.',
                                              nodes[path][0], isolate=path))
                    continue
                if len(path) > 2 and path[2] in TOOL_ARGUMENTS:
                    path = (*path[:2], *path[3:])
            # Scalar list vocabularies and union alternatives belong to one field.
            while path and path not in nodes:
                path = path[:-1]
            if not path:
                raise OutputValidationError(reason) from exc
            typ, raw = nodes[path]
            model = model_type(typ, raw)
            if (not wire and self.revision_scope is not None and model and issubclass(model, MDTAction)
                    and error['type'] == 'value_error' and not raw.get('p_refs')):
                continue  # The wire already localized the missing patient source.
            if model and issubclass(model, TreatmentEpisode) and error['type'] == 'value_error':
                issues.append(Problem(path, reason, typ, isolate=path))
                continue
            if model and issubclass(model, PatientFinding) and error['type'] == 'value_error':
                continue  # captured by the independent two-field date validator
            if isinstance(path[-1], int):
                if model:
                    if error['type'] == 'model_type':
                        raise OutputValidationError('expected a complete item within the role schema') from exc
                    raise OutputValidationError(reason) from exc
                path = path[:-1]
            if not path or path not in nodes:
                raise OutputValidationError(reason) from exc
            if path[-1] in ('p_refs', 'e_refs') and error['type'] in ('missing', 'too_short'):
                if wire and revision_status_replacement(path) and path[-1] == 'p_refs':
                    parent = path[:-1]
                    members = ('statement', 'p_refs')
                    correction = create_model('PatientStatusCorrection', __base__=WireModel,
                                              **{name: (nodes[(*parent, name)][0], ...) for name in members})
                    issues.append(Problem(parent, 'Supply the complete patient status statement and the original P '
                                                 'references that directly support it.', correction,
                                          members=members, category='related_fields'))
                    continue
                if wire and self.revision_scope is not None:
                    source_kind = 'original patient passages' if path[-1] == 'p_refs' else 'evidence excerpts'
                    issues.append(Problem(path, f'Choose the visible {source_kind} that directly support this edit.',
                                          nodes[path][0], category='required_source'))
                    continue
                raise OutputValidationError('required source is missing from submitted content') from exc
            if wire and path[-1] in ('target','target_id'):
                reason = 'use the exact reference attached to the applicable item in this request'
            if wire and path == ('confirmed_pharmacy_actions',) and not self.contract.eligible_pharmacy_actions:
                reason = 'This draft has no eligible pharmacy actions. Replace the list with [].'
            if (NARRATIVE_SCHEMA in get_args(nodes[path][0])
                    or issubclass(self.schema, ChairSynthesis)) and (
                    error['type'] == 'string_pattern_mismatch' and error.get('ctx', {}).get('pattern') == r'\S'
                    or error['type'] == 'string_too_short' and error.get('ctx', {}).get('min_length') == 1):
                reason = 'Supply complete, nonblank clinical text.'
            issues.append(Problem(path, reason, nodes[path][0], self._scope(path)))
        return issues

    def _revision_effects(self, semantic):
        """A known withdrawal can break an untouched link even if a sibling edit cannot parse."""
        action_edits = [row for _, row in list_rows(semantic, 'actions')]
        if any(not isinstance(e, dict) or 'replacement' not in e or 'target_id' not in e for e in action_edits):
            return
        targets = [e['target_id'] for e in action_edits if e['target_id'] is not None]
        if (any(not isinstance(key, str) or key not in self.contract.actions for key in targets)
                or len(set(targets)) != len(targets)):
            return
        withdrawn = {e['target_id'] for e in action_edits if e['target_id'] and e['replacement'] is None}
        remaining = self.contract.actions.keys() - withdrawn
        has_actions = remaining or any(e['replacement'] is not None for e in action_edits)
        if issue := action_reason_problem(has_actions, semantic.get('no_action_reason')):
            yield issue
        if not withdrawn:
            return
        original = self.payload['draft_to_revise']
        if not has_actions and not (semantic.get('no_action_reason') or original.get('no_action_reason')):
            yield Problem(('no_action_reason',), 'Explain the clinical reason for withdrawing the remaining actions.',
                          WireNarrative)
        needs_links = False
        for section in ('sequence', 'decision_gaps'):
            edits = [row for _, row in list_rows(semantic, section)]
            if any(not isinstance(e, dict) or 'target_id' not in e for e in edits):
                continue
            indices = self.contract.originals.get(section, {})
            changed = [e['target_id'] for e in edits if e['target_id'] is not None]
            if any(not isinstance(key, str) or key not in indices for key in changed):
                continue
            affected = [indices[row['target_id']] for row in original.get(section, [])
                        if row['target_id'] not in changed and withdrawn.intersection(row['action_refs'])]
            if affected:
                needs_links = True
                yield dependent_edit_problem(section, affected)
        if needs_links:
            for i, edit in enumerate(action_edits):
                new = edit['replacement']
                if edit['target_id'] is None and isinstance(new, dict) and not new.get('action_key'):
                    yield Problem(('actions', i, 'replacement', 'action_key'),
                                  'Give this new action a semantic key if a corrected step should link to it.',
                                  ActionKey | None)

    def _validated(self, candidate):
        if self.contract.action_revision is not None:
            # Atomic replacement of specified actions through the canonical revision boundary.
            wire = self.contract.schema.model_validate(candidate)
            typed = self.contract.action_revision.decode(wire)
            final = self.validate(typed.model_copy(deep=True)) if self.validate else typed
            self.accepted_input = typed
            return final
        semantic = self._semantic_input(candidate)
        self.validate_memory_references(semantic)
        wire = self.contract.schema
        slots = {p:(t,v) for p,t,v in typed_locations(wire, semantic, check_shape=True,
                                                     repair_sources=self.revision_scope is not None)}
        issues = []
        if self.stage == 'orchestrator' and not semantic.get('current_status'):
            raise OutputValidationError('current patient status requires original P references')
        specialist_role = self.stage if self.stage in ClinicalRoles else self.specialist_role
        specialist = semantic if self.stage in ClinicalRoles else semantic.get('assessment')
        if specialist_role and isinstance(specialist, dict) and specialist.get('applicability') == 'not_applicable':
            details = specialist.get('specialty_details')
            if (not specialist.get('limitations') or specialist.get('proposed_actions')
                    or isinstance(details, dict) and (details.get('plans') or details.get('checks'))):
                raise OutputValidationError('not_applicable requires a reason and no proposed plans or actions')
        try:
            wire.model_validate(semantic)
        except ValidationError as exc:
            issues.extend(self._field_errors(exc, slots, wire=True))
        decoded, bindings = self._decode(semantic)
        issues.extend(bindings)
        if self.stage == 'orchestrator':
            for rule in (decision_content_problem, action_reason_problem):
                if issue := rule(decoded.get('actions'), decoded.get('no_action_reason')):
                    issues.append(issue)
            issues.extend(chair_content_problems(semantic, patient_text=self.patient))
            allowed = {self.contract.paths[s] for s in self.contract.specialist}
            differences = [row for _, row in list_rows(decoded, 'specialist_differences')]
            dispositions = [row for _, row in list_rows(decoded, 'specialist_dispositions')]
            issues.extend(disposition_problems(differences, dispositions, self.contract.active_roles, allowed))
        elif specialist_role and isinstance(specialist, dict):
            def prefix_problem(problem):
                prefix = () if self.stage in ClinicalRoles else ('assessment',)
                isolate = (*prefix, *problem.isolate) if problem.isolate else None
                return replace(problem, path=(*prefix, *problem.path), isolate=isolate)

            issues.extend(prefix_problem(problem) for problem in specialist_content_problems(specialist, specialist_role))
            if specialist_role == 'primary_oncology':
                issues.extend(prefix_problem(problem) for problem in treatment_episode_problems(
                    specialist, self.payload['patient_spans'], focused=self.contract.focused))
            if self.contract.focused and specialist_role == 'molecular_pathology':
                decoded_specialist = decoded if self.stage in ClinicalRoles else decoded.get('assessment', {})
                for i, row in list_rows(decoded_specialist.get('specialty_details'), 'results'):
                    if isinstance(row, dict):
                        path = (() if self.stage in ClinicalRoles else ('assessment',))
                        path = (*path, 'specialty_details', 'results', i)
                        issues.extend(molecular_result_problems(row, path, self.patient, require_excerpt=True))
        elif self.stage == 'revise':
            issues.extend(self._revision_effects(semantic))
        issues.extend(stage_content_problems(semantic, self.stage, patient_text=self.patient))
        for section in QUERY_SECTIONS:
            for i, task in list_rows(semantic, section):
                if (isinstance(task, dict) and isinstance(task.get('provider'), str)
                        and task['provider'] in self.contract.query_providers):
                    issues.extend(task_problems(task, (section, i), self.contract.corpora))
        if self.stage == 'pharmacy_delta' or specialist_role == 'oncology_pharmacy':
            if self.stage == 'pharmacy_delta':
                details, field = decoded, ('checks',)
            elif self.stage == 'oncology_pharmacy':
                details, field = decoded.get('specialty_details', {}), ('specialty_details', 'checks')
            else:
                opinion = decoded.get('assessment', {})
                details = opinion.get('specialty_details', {}) if isinstance(opinion, dict) else {}
                field = ('assessment', 'specialty_details', 'checks')
            if isinstance(details, dict) and isinstance(details.get('checks'), list):
                targets = {target.id: target for target in self.refs.pharmacy}
                issues.extend(pharmacy_check_problems(details['checks'], targets, field))
        nodes = {p:(t,v) for p,t,v in typed_locations(self.schema, decoded)}
        for path, (typ, raw) in nodes.items():
            model = model_type(typ, raw)
            if model is None or not isinstance(raw, dict):
                continue
            if issubclass(model, AssessmentItem) and revision_status_replacement(path):
                continue  # The wire requires a P source and offers a statement-and-source correction.
            if issubclass(model, AssessmentItem) and not (raw.get('p_refs') or raw.get('e_refs')):
                if issubclass(model, DraftAssessment) and raw.get('source_status') == 'unresolved':
                    continue
                if self.revision_scope is not None and path[-1] == 'replacement':
                    members = ('statement', 'p_refs', 'e_refs')
                    statement_path = (*path, 'statement')
                    statement_errors = list(dict.fromkeys(issue.reason for issue in issues
                                                          if issue.path == statement_path))
                    correction = create_model('RevisionAssessmentCorrection', __base__=AssessmentSourceCorrection,
                                              statement=(slots[statement_path][0], ... if statement_errors else None),
                                              p_refs=(slots[(*path, 'p_refs')][0], Field(default_factory=list)),
                                              e_refs=(slots[(*path, 'e_refs')][0], Field(default_factory=list)))
                    statement_instruction = ('Correct the statement: ' + ' | '.join(statement_errors) if statement_errors
                                             else 'Include statement only if its wording needs correction.')
                    issues.append(Problem(path, 'Supply the visible P or E references that directly support the statement. '
                                               + statement_instruction,
                                          correction, members=members, category='related_fields'))
                    continue
                raise OutputValidationError('assessment requires a P or E reference')
            if path[:1] == ('current_status',) and issubclass(model, AssessmentItem) and not raw.get('p_refs'):
                raise OutputValidationError('current patient status requires original P references')
            if not issubclass(model, PatientFinding):
                continue
            try:
                ObservationTiming.model_validate({k: raw[k] for k in TIMING if k in raw})
            except ValidationError as timing:
                check_error_shape(timing)
                issues.append(Problem(path, 'Verify observation_date and date_precision together against the cited patient source.',
                                      TimingCorrection, self._observation_scope(candidate, path),
                                      TIMING, 'related_fields'))
        try:
            canonical_schema = MDTDraft if self.stage == 'orchestrator' else self.schema
            typed = canonical_schema.model_validate(decoded)
        except ValidationError as exc:
            if not issues:
                issues.extend(self._field_errors(exc, nodes, wire=False))
            else:
                check_error_shape(exc)
                # Canonical business validators can still locate additional errors on independent rows.
                independent = [e for e in exc.errors() if e['type'] == 'value_error']
                if independent:
                    issues.extend(self._field_errors(ValidationError.from_exception_data(self.schema.__name__, independent),
                                                     nodes, wire=False))
        else:
            # Never apply an edit with a failed target binding to a different original item.
            if not issues or self.stage != 'revise':
                try:
                    self.contract.validate_sources(typed, check_duplicates=not issues)
                    if self.contract.focused and not issues:
                        self._check_focused_coverage(typed)
                    if self.contract.grouped_molecular:
                        # Overlapping selections cannot be presented as distinct original reports.
                        groups = []
                        for report in typed.patient_findings:
                            refs = set(report.p_refs)
                            overlapping = [group for group in groups if refs & group]
                            if overlapping:
                                refs.update(*overlapping)
                                groups = [group for group in groups if group not in overlapping]
                            groups.append(refs)
                        order = {ref: index for index, ref in enumerate(self.patient)}
                        selections = [sorted(group, key=order.__getitem__) for group in groups]
                        typed.patient_findings = [PatientFinding(p_refs=refs, certainty='reported',
                                                  statement='\n'.join(self.patient[ref] for ref in refs))
                                                  for refs in sorted(selections, key=lambda refs: order[refs[0]])]
                    final = self.validate(typed.model_copy(deep=True)) if self.validate else typed
                except LocalError as exc:
                    issues.extend(exc.problems)
                else:
                    if not issues:
                        self.accepted_input = typed
                        return final
        issues = self._wire_scopes(issues, slots)
        raise LocalError(*ordered_problems(issues))

    def _check_focused_coverage(self, output):
        if self.stage == 'prepare':
            coverage = output.medication_coverage
            if coverage == 'extracted' and not output.actual_medications:
                raise OutputValidationError('extracted medication coverage requires a sourced medication entry')
            if coverage == 'no_relevant_exposure' and output.actual_medications:
                raise OutputValidationError('no relevant exposure conflicts with submitted medication entries')
            if coverage == 'insufficient_information' and not output.limitations:
                raise OutputValidationError('explain which medication information could not be verified')
        elif (self.stage in FOCUSED_JUDGMENT_ROLES or self.specialist_role in FOCUSED_JUDGMENT_ROLES
              or self.contract.grouped_molecular):
            opinion = output if self.stage in ClinicalRoles else getattr(output, 'assessment', None)
            if (opinion is not None and opinion.execution_status == 'completed'
                    and not opinion.assessment):
                raise OutputValidationError('an applicable specialty must supply its source-linked clinical judgment')

    def _wire_scopes(self, issues, slots):
        result = []
        pending_keys = any(issue.path[-1] == 'action_key' for issue in issues)
        for issue in issues:
            path = issue.path
            if self.stage == 'pharmacy_delta' and len(path) == 3 and path[0] == 'checks' and path[-1] == 'target':
                row = path[:-1]
                # Both an invalid wire label and a duplicate bound target require a new assessment.
                result.append(Problem(row, 'Reassess this entire check against a distinct target in this request. '
                                      'Supply the target, status, assessment and supporting sources together.',
                                      slots[row][0], isolate=row, category='target_binding'))
                continue
            # Canonical validation runs after source-only adoptions are hydrated. Map any
            # resulting finding back to the model-visible adoption instead of a hidden field.
            if (path not in slots and len(path) >= 3 and path[0] in {'current_status', 'timeline'}
                    and isinstance(slots.get(path[:2], (None, None))[1], dict)
                    and slots[path[:2]][1].get('source_ref')):
                path = (*path[:2], 'source_ref')
                issue = replace(issue, path=path,
                                reason='Review the visible adopted source; its hydrated content is not acceptable here. '
                                       + issue.reason)
            # Canonical draft validators use stored names. A repair always edits the semantic answer.
            if path not in slots and path[-1] != 'action_ids':
                raise RuntimeError('repair target outside the model-facing contract')
            if path[-1] == 'action_ids':
                path = (*path[:-1], 'action_refs')
                if path not in slots:
                    raise RuntimeError('repair target outside the model-facing contract')
                annotation = list[vocabulary('LinkedAction', self.action_mapping)]
                issue = replace(issue, reason='Link distinct actions retained in this submission. Each sequence step needs an action.')
            elif issue.dependent_rows:
                annotation = self.contract.dependent_edits(path[0], issue.dependent_rows, self.action_mapping,
                                                            pending_keys=pending_keys)
            elif self.stage == 'revise' and path == ('no_action_reason',) and issue.annotation not in (str, type(None)):
                annotation = WireNarrative
            elif issue.members or path == ('no_action_reason',) and issue.annotation != str:
                annotation = issue.annotation
            elif path[-1] in ('action_refs', 'action_key') and issue.annotation != str:
                annotation = issue.annotation
            else:
                annotation = slots[path][0]
            result.append(replace(issue, path=path, annotation=annotation))
        return result

    def validate_memory_references(self, value, *, repair=None):
        if self.stage not in (*ClinicalRoles, 'orchestrator', 'revise', 'pharmacy_delta', 'evidence_auditor', 're_review'):
            return
        exempt = ()
        if 'memory_overtriggered_ids' in self.schema.model_fields:
            exempt = ('memory_overtriggered_ids',) if repair is None else tuple(
                f'edit_{i}' for i, issue in enumerate(repair.issues, 1) if issue.path == ('memory_overtriggered_ids',))
        if paths := memory_reference_paths(value, exempt_fields=exempt):
            issue = {'category': 'memory_ebm_violation', 'paths': [list(path) for path in paths],
                     'submission': len(self.attempts)}
            self.memory_violations.append(issue)
            raise MemoryReferenceError(paths)

    def submit(self, raw, *, repair=None, last=False, expanded=False):
        if repair is not None and repair is not self.repair:
            raise OutputValidationError('field repair does not belong to this request and candidate')
        record = {'mode': 'repair' if repair else 'submission', 'status': 'rejected',
                  'detected_problems': [], 'attempted_fields': [], 'applied_fields': [],
                  'final_accepted_fields': [], 'isolated_items': []}
        self.attempts.append(record)
        self.detected = []
        self.merged = None
        self.patch_error = None
        self.final_fields, self.isolated = [], []
        self.accepted_input = None
        if repair is not None:
            repair.applied_fields = []
            record['allowed_scope'] = [p.record() for p in repair.issues]
        else:
            self.repair = None
        try:
            raw = json_object(raw)
            if repair is not None:
                repair.note_attempt(raw)
            elif not expanded:
                self.submitted = deepcopy(raw)
                self.original_candidate = None
                self.applied_repair_paths.clear()
            self.validate_memory_references(raw, repair=repair)
            check_submission_identity(raw)
            if 'role' in raw and (repair or self.stage not in ClinicalRoles or raw['role'] != self.stage):
                raise OutputValidationError('wrong role for this submission')
            if self.revision_scope is not None and not repair and not expanded:
                raw = self.revision_scope.expand(raw, self.contract.schema)
                self.validate_memory_references(raw)
            if not repair and not expanded:
                self.original_candidate = deepcopy(raw) if self.revision_scope is not None else self.submitted
            raw, removed = self._deduplicate_sources(repair.schema if repair else self.contract.schema, raw)
            if removed:
                record['duplicate_source_references_removed'] = removed
            semantic_chair = issubclass(self.schema, ChairSynthesis)
            if not semantic_chair or repair is not None:
                self.contract.validate_sources(raw, check_duplicates=repair is not None)
            if self.guard:
                self.guard(raw)
            candidate = raw
            if repair is not None:
                try:
                    candidate = repair.apply(raw)
                except ValidationError as exc:
                    self.patch_error = ' | '.join(f"{location(e['loc'])}: {e['msg']}" for e in exc.errors(include_input=False))
                    candidate = repair.valid_edits(raw)
            if repair:
                self.validate_memory_references(candidate)
                if not semantic_chair:
                    self.contract.validate_sources(candidate, check_duplicates=False)
                if self.guard:
                    self.guard(candidate)
                self.applied_repair_paths.update(tuple(path) for path in repair.applied_fields)
            if self.bind_episode_dates:
                opinion = candidate if self.stage == 'primary_oncology' else candidate.get('assessment')
                bindings = bind_episode_date_spellings(opinion, self.patient) if isinstance(opinion, dict) else []
                if bindings:
                    candidate = deepcopy(candidate)
                    opinion = candidate if self.stage == 'primary_oncology' else candidate['assessment']
                    for path, spelling in bindings:
                        at(opinion, path[:-1])[path[-1]] = spelling
                    record['episode_date_spelling_bindings'] = [
                        (['assessment', *path] if self.stage != 'primary_oncology' else list(path))
                        for path, _ in bindings
                    ]
            self.merged = candidate
            try:
                result = self._validated(candidate)
                self.validate_memory_references(result)
            except LocalError as exc:
                self.detected = list(exc.problems)
                if not last:
                    repair_input = self._semantic_input(candidate)
                    for problem in exc.problems:
                        if problem.members != TIMING or problem.path[:1] != ('timeline',) or len(problem.path) != 2:
                            continue
                        row = at(repair_input, problem.path)
                        reference = row.get('source_ref') if isinstance(row, dict) else None
                        original = self.contract.adoptions['timeline'].get(reference)
                        if original is not None:
                            at(repair_input, problem.path[:-1])[problem.path[-1]] = {
                                name: getattr(original, name) for name in PatientFinding.model_fields}
                    self.repair = Repair(repair_input, exc.problems, revision_scope=self.revision_scope)
                    record['allowed_scope'] = [p.record() for p in self.repair.issues]
                if not last or not exc.problems or not all(p.isolate for p in exc.problems):
                    raise
                result = self._isolate(candidate, exc.problems)
                self.validate_memory_references(result)
            else:
                self.final_fields = list(leaf_paths(self._semantic_input(candidate)))
        except (OutputValidationError, ValidationError) as exc:
            if isinstance(exc, MemoryReferenceError):
                record['detected_problems'] = [self.memory_violations[-1]]
            record['rejection_reason'] = str(exc)
            if not self.detected and not record['detected_problems']:
                record['detected_problems'] = [{'category': 'submission', 'reason': str(exc), 'allowed_fields': []}]
            raise
        else:
            record.update(status='partial' if self.isolated else 'accepted',
                          final_accepted_fields=self.final_fields,
                          isolated_items=[item.location for item in self.isolated])
            if isinstance(result, MDTDraft) and self.isolated:
                result = result.model_copy(update={'unresolved_items': [*result.unresolved_items, *self.isolated]})
            return result
        finally:
            if self.detected:
                record['detected_problems'] = [p.record() for p in self.detected]
            if repair is not None:
                record.update(attempted_fields=repair.attempted_fields, applied_fields=repair.applied_fields,
                              repair_validation_error=self.patch_error,
                              merged_candidate=self.merged)

    def retain_valid_candidate(self, reason):
        """Revalidate the latest complete merge, including useful earlier patches."""
        if self.merged is None or not self.detected or any(p.isolate is None for p in self.detected):
            return None
        try:
            return self.submit(self.merged, last=True, expanded=True)
        except (OutputValidationError, ValidationError):
            return None
        finally:
            self.attempts[-1]['mode'] = 'local_revalidation_after_' + reason

    def check_unusable_patch_boundary(self, arguments):
        """Check the readable portion of a failed reply before revalidating the original."""
        if arguments is None or isinstance(arguments, str) and not arguments.strip():
            return
        partial = False
        if isinstance(arguments, str):
            try:
                value = decode_json(arguments)
            except json.JSONDecodeError:
                partial = True
                try:
                    value = from_json(arguments.encode(), partial_mode=True, catch_duplicate_keys=True,
                                      allow_inf_nan=False)
                except (ValueError, RecursionError) as exc:
                    raise OutputValidationError('patch arguments do not have a unique JSON interpretation') from exc
            except (ValueError, RecursionError) as exc:
                raise OutputValidationError('patch arguments do not have a unique JSON interpretation') from exc
        else:
            value = arguments
        if not isinstance(value, dict):
            raise OutputValidationError('patch arguments must be an object')
        self.validate_memory_references(value, repair=self.repair)
        check_submission_identity(value)
        self.contract.validate_sources(value)
        if value.keys() - self.repair.schema.model_fields.keys():
            raise OutputValidationError('patch contains fields outside its authorized scope')
        if not partial:
            for _ in typed_locations(self.repair.schema, value, check_shape=True):
                pass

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
            if self.stage in {'orchestrator', 'revise'}:
                dependent_locations = {}
                withdrawn = set()
                for path in removed:
                    if len(path) != 2 or path[0] != 'actions':
                        continue
                    row = at(candidate, path)
                    if not isinstance(row, dict):
                        continue
                    if self.stage == 'revise':
                        # Removing a replacement retains the original action, but its temporary
                        # key must not survive in newly added dependent objects.
                        row = row.get('replacement')
                    if isinstance(row, dict) and row.get('action_key'):
                        withdrawn.add(row['action_key'])
                for section in ('sequence', 'decision_gaps'):
                    available = [i for i in range(len(candidate.get(section, []))) if (section, i) not in removed]
                    for index, edit in list_rows(remaining, section):
                        row = edit.get('replacement') if self.stage == 'revise' and isinstance(edit, dict) else edit
                        refs = row.get('action_refs') if isinstance(row, dict) else None
                        if not isinstance(refs, list) or not withdrawn.intersection(refs):
                            continue
                        retained = [ref for ref in refs if ref not in withdrawn]
                        if section == 'sequence' and not retained:
                            dependent_locations[('sequence', available[index])] = [
                                'This timing step depended only on an isolated action; no dangling reference is retained.']
                        else:
                            row['action_refs'] = retained
                if dependent_locations:
                    removed.update(dependent_locations)
                    remaining = deepcopy(candidate)
                    for path in sorted(removed, reverse=True):
                        at(remaining, path[:-1]).pop(path[-1])
                    for section in ('sequence', 'decision_gaps'):
                        for _, edit in list_rows(remaining, section):
                            row = edit.get('replacement') if self.stage == 'revise' and isinstance(edit, dict) else edit
                            refs = row.get('action_refs') if isinstance(row, dict) else None
                            if isinstance(refs, list):
                                row['action_refs'] = [ref for ref in refs if ref not in withdrawn]
            try:
                result = self._validated(remaining)
            except LocalError as exc:
                if not exc.problems:
                    raise
                # Validators run in order. Each pass removes at least one distinct original row.
                problems = exc.problems
                continue
            self.final_fields = [p for p in leaf_paths(self._semantic_input(candidate))
                                 if not any(tuple(p[:len(row)]) == row for row in removed)]
            def original_item(path):
                # A repair of the enclosing collection may introduce or reorder rows.
                # Its original is in the submission receipt and has no item-level pairing.
                if any(p == path[:len(p)] for p in self.applied_repair_paths):
                    return None
                raw = at(self.original_candidate, path)
                return json.dumps(raw, ensure_ascii=False) if raw != at(candidate, path) else None

            self.isolated = [IsolatedItem(stage=self.stage, location=location(path),
                reason=' | '.join(reasons), submitted_json=json.dumps(at(candidate, path), ensure_ascii=False),
                original_json=original_item(path))
                for path, reasons in sorted(removed.items())]
            return result


class SemanticChairRecovery(CandidateRecovery):
    """Recover request-local clinical semantics, then assemble the canonical Chair draft."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.semantic_report = {'status': 'PASS', 'findings': []}
        self.assembly_result = None
        self.provenance = {}
        self.binding = deepcopy(getattr(self.refs, 'chair_binding', self.payload))
        self.documented_medications = documented_medication_names(self.payload)
        visible_keys = {row['judgment_key'] for row in self.payload.get('independent_judgments', [])}
        if visible_keys != {row['judgment_key'] for row in self.binding.get('independent_judgments', [])}:
            raise ValueError('visible judgments and Chair binding snapshot differ')

    def _semantic_input(self, candidate):
        return deepcopy(candidate)

    @staticmethod
    def _canonical_path(path, semantic):
        if not path:
            return path
        section = path[0]
        mapping = {
            'current_status': ('overall_assessment', 'statement'),
            'decision_gaps': 'unresolved_issues',
        }
        if section == 'current_status':
            return mapping[section]
        if section in mapping:
            return (mapping[section], *path[1:])
        if section in ('specialist_differences', 'sequence'):
            if section == 'specialist_differences':
                rows = [i for i, row in enumerate(semantic['specialist_dispositions']) if row.get('difference') is not None]
                if len(path) > 1 and isinstance(path[1], int) and path[1] < len(rows):
                    return ('specialist_dispositions', rows[path[1]], 'difference')
            if section == 'sequence':
                rows = [i for i, row in enumerate(semantic['actions']) if (relation := row.get('dependency'))
                        and (relation.get('condition') or relation.get('after'))]
                if len(path) > 1 and isinstance(path[1], int) and path[1] < len(rows):
                    field = path[2] if len(path) > 2 else None
                    field = {'action_ids': 'after', 'p_refs': 'p_refs', 'e_refs': 'e_refs'}.get(field, 'condition')
                    return ('actions', rows[path[1]], 'dependency', field)
        if section == 'specialist_dispositions' and len(path) > 2 and path[2] == 'statement':
            return ('specialist_dispositions', path[1], 'rationale')
        if section == 'actions' and len(path) > 1 and 'adopt_judgment_key' in semantic['actions'][path[1]]:
            return ('actions', path[1], 'adopt_judgment_key')
        return path

    def _schema_rule_problem(self, error, slots):
        loc = tuple(error.get('loc', ()))
        message = error.get('msg', '')
        if any(reason in message for reason in ('related_judgment_keys requires difference',
                                                'difference requires related_judgment_keys')):
            members = ('difference', 'related_judgment_keys')
            correction = create_model(
                'ChairDifferenceCorrection', __base__=WireModel,
                __validators__={'difference_has_participants': model_validator(mode='after')(
                    ChairDisposition.difference_has_participants)},
                **{name: (slots[(*loc, name)][0], ...) for name in members},
            )
            return Problem(loc, 'For a substantive disagreement, supply its clinical explanation and the applicable '
                                'judgment keys. If there is no material disagreement, use null and [].',
                           correction, members=members, category='related_fields')
        targets = (
            ('no_action_reason must be null when actions are present', ('no_action_reason',)),
            ('empty actions requires an explicit no_action_reason', ('no_action_reason',)),
        )
        target = next((path for text, path in targets if text in message), None)
        if target is None:
            return None
        if target not in slots:
            raise OutputValidationError(f'unmapped semantic Chair rule rejection: {message}')
        isolate = target[:2] if len(target) >= 2 and target[0] == 'actions' and isinstance(target[1], int) else None
        return Problem(target, message, slots[target][0], isolate, category='business_rule')

    @staticmethod
    def _action_branch_error(error, slots):
        path = error['loc']
        if len(path) > 2 and path[0] == 'actions':
            marker = str(path[2])
            if marker.startswith('function-after['):
                marker = marker.rsplit(', ', 1)[-1].removesuffix(']')
            if marker not in {'ChairAction', 'ChairAdoptedAction'}:
                return error
            annotation, raw = slots[path[:2]]
            branch = model_type(annotation, raw)
            if branch is not None and branch.__name__ != marker:
                return None
            return {**error, 'loc': (*path[:2], *path[3:])}
        return error

    def _disposition_coverage(self, semantic, slots, issues, judgments):
        path = ('specialist_dispositions',)
        dispositions = semantic.get(path[0])
        if not isinstance(dispositions, list):
            return None
        # An identity edit can supply a missing specialty. Edits to a row's other fields cannot.
        if any(issue.path[:1] == path and (len(issue.path) <= 2 or issue.path[2] == 'judgment_key')
               for issue in issues):
            return None
        roles = {key: judgment['role'] for key, judgment in judgments.items()}
        covered = {roles[key] for row in dispositions if isinstance(row, dict)
                   and isinstance(key := row.get('judgment_key'), str) and key in roles}
        missing = set(roles.values()) - covered
        if not missing:
            return None
        item, = get_args(slots[path][0])
        allowed = vocabulary('MissingSpecialtyJudgment', [key for key, role in roles.items() if role in missing])
        addition = create_model('AdditionalChairDisposition', __base__=item, judgment_key=(allowed, ...))
        annotation = Annotated[list[addition], Field(min_length=len(missing), max_length=len(missing))]
        return Problem(path, 'Append one substantive disposition for each missing specialty: '
                       + ', '.join(sorted(missing)), annotation, category='disposition_coverage', append_only=True)

    def _validated(self, candidate):
        semantic = deepcopy(candidate)
        wire = self.contract.schema
        slots = {p: (t, v) for p, t, v in typed_locations(wire, semantic, check_shape=True)}
        issues = []
        self.assembly_result = None
        self.action_mapping = {}
        self.provenance = {}
        self.semantic_report = validate_semantics(
            semantic, schema=wire.model_json_schema(), documented_medications=self.documented_medications,
        )
        try:
            wire.model_validate(semantic)
        except ValidationError as exc:
            remaining = []
            for error in exc.errors(include_url=False):
                error = self._action_branch_error(error, slots)
                if error is None:
                    continue
                if error['type'] == 'value_error' and (rule := self._schema_rule_problem(error, slots)):
                    issues.append(rule)
                else:
                    remaining.append(error)
            if remaining:
                issues.extend(self._field_errors(exc, slots, wire=True, errors=remaining))
        for finding in self.semantic_report['findings']:
            if finding['status'] != 'REJECT':
                continue
            path = tuple(int(part) if part.isdigit() else part for part in finding['path'].split('/')) if finding['path'] else ()
            if path not in slots:
                path = path[:-1]
            if not path or path not in slots:
                raise OutputValidationError('semantic rejection has no model-visible repair target: ' + finding['path'])
            isolate = path[:2] if len(path) >= 2 and path[0] == 'actions' and isinstance(path[1], int) else None
            issues.append(Problem(path, finding['reason'], slots[path][0], isolate, category=finding['code']))
        try:
            sources, judgments = chair_binding(self.binding)
        except (ValueError, TypeError, KeyError) as exc:
            raise OutputValidationError(f'invalid Chair binding snapshot: {exc}') from exc
        issues.extend(replace(issue, annotation=slots[issue.path][0])
                      for issue in chair_binding_problems(semantic, judgments, sources))
        if coverage := self._disposition_coverage(semantic, slots, issues, judgments):
            issues.append(coverage)

        typed = None
        try:
            typed = self.schema.model_validate(semantic)
        except ValidationError as exc:
            for error in exc.errors(include_input=False, include_url=False):
                error = self._action_branch_error(error, slots)
                if error and error['type'] == 'value_error':
                    if (rule := self._schema_rule_problem(error, slots)) is None:
                        raise OutputValidationError(error['msg']) from exc
                    issues.append(rule)
        if typed is not None and not issues:
            # The dynamic wire schema localizes invalid or duplicate P/E lists.
            # Also check inline references before assembly can persist the answer.
            self.contract.validate_sources(semantic)
            try:
                assembled = assemble_chair_draft(typed, self.binding)
            except ValueError as exc:
                raise OutputValidationError(f'Chair assembly or source integrity rejection: {exc}') from exc
            self.assembly_result = assembled
            self.action_mapping = dict(assembled.action_mapping)
            self.provenance = dict(assembled.provenance)
            try:
                final = self.validate(assembled.draft.model_copy(deep=True)) if self.validate else assembled.draft
            except LocalError as exc:
                for problem in exc.problems:
                    path = self._canonical_path(problem.path, semantic)
                    if path not in slots:
                        if problem.path[:1] == ('timeline',):
                            raise OutputValidationError(
                                f'inherited Chair timeline rejected at {location(problem.path)}: {problem.reason}'
                            ) from exc
                        raise RuntimeError(f'canonical repair target outside semantic Chair contract: {problem.path}')
                    isolate = path[:2] if problem.isolate and path[0] == 'actions' else None
                    issues.append(replace(problem, path=path, annotation=slots[path][0], isolate=isolate))
            else:
                self.accepted_input = typed
                return final
        raise LocalError(*ordered_problems(issues))

    def _isolate(self, candidate, problems):
        removed = {}
        roots = set()
        actions = candidate.get('actions', [])
        graph = {}
        for action in actions:
            if isinstance(action, dict) and isinstance(key := action.get('action_key'), str):
                dependencies = graph.setdefault(key, set())
                relation = action.get('dependency')
                if isinstance(relation, dict) and isinstance(parents := relation.get('after'), list):
                    dependencies.update(ref for ref in parents if isinstance(ref, str))
        while True:
            available = [i for i in range(len(actions)) if ('actions', i) not in removed]
            for problem in problems:
                if problem.isolate is None or problem.isolate[:1] != ('actions',):
                    raise LocalError(*problems)
                current = problem.isolate[1]
                if current >= len(available):
                    raise LocalError(*problems)
                original = available[current]
                row = actions[original]
                if isinstance(row, dict) and isinstance(row.get('action_key'), str):
                    roots.add(row['action_key'])
                removed.setdefault(('actions', original), []).append(problem.reason)
            closure = dependency_isolation_closure(graph, roots)
            for index, row in enumerate(actions):
                if isinstance(row, dict) and row.get('action_key') in closure:
                    removed.setdefault(('actions', index), []).append('A prerequisite action was isolated.')
            remaining = deepcopy(candidate)
            for path in sorted(removed, reverse=True):
                at(remaining, path[:-1]).pop(path[-1])
            removed_links = set()
            for index, issue in enumerate(remaining.get('unresolved_issues', [])):
                if isinstance(issue, dict) and isinstance(issue.get('action_keys'), list):
                    refs = issue['action_keys']
                    removed_links.update(('unresolved_issues', index, 'action_keys', offset)
                                         for offset, key in enumerate(refs) if isinstance(key, str) and key in closure)
                    issue['action_keys'] = [key for offset, key in enumerate(refs)
                                            if ('unresolved_issues', index, 'action_keys', offset) not in removed_links]
            try:
                result = self._validated(remaining)
            except LocalError as exc:
                if not exc.problems or all(p.isolate is None for p in exc.problems):
                    raise
                problems = exc.problems
                continue
            self.final_fields = [p for p in leaf_paths(candidate)
                                 if tuple(p) not in removed_links and not any(tuple(p[:len(row)]) == row for row in removed)]
            self.isolated = [IsolatedItem(stage=self.stage, location=location(path),
                reason=' | '.join(dict.fromkeys(reasons)),
                submitted_json=json.dumps(at(candidate, path), ensure_ascii=False), original_json=None)
                for path, reasons in sorted(removed.items())]
            return result

    def submit(self, *args, **kwargs):
        try:
            return super().submit(*args, **kwargs)
        finally:
            if self.attempts:
                self.attempts[-1]['semantic_validation'] = deepcopy(self.semantic_report)
