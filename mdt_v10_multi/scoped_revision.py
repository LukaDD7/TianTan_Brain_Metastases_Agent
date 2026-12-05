"""Build actionable revision context and preserve historical scoped replacements."""
from dataclasses import dataclass
from typing import Literal

from pydantic import Field, create_model

from mdt_v10.llm import OutputValidationError

from .contract import distinct_list
from .decision import apply_revision
from .fields import WireModel
from .interface import finding_id
from .models import DraftEdit, DraftRevision, MDTAction, MDTDraft


def _rows_with_label(value, field):
    if isinstance(value, list):
        for item in value:
            yield from _rows_with_label(item, field)
    elif isinstance(value, dict):
        if field in value:
            yield value[field], value
        for item in value.values():
            yield from _rows_with_label(item, field)


def _sources_in(value):
    if isinstance(value, list):
        for item in value:
            yield from _sources_in(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in {'p_refs', 'e_refs'}:
                yield from item
            else:
                yield from _sources_in(item)


def revision_focus(draft, findings, context):
    """Place exact targets next to their dependencies using the existing request labels."""
    rows = dict(_rows_with_label(draft, 'target_id'))
    upstream = dict(_rows_with_label(context['upstream_opinions'], 'source_id'))
    links = [*draft['sequence'], *draft['decision_gaps']]
    focus = []
    for finding in findings:
        if finding['scope'] != 'decision':
            continue
        target = finding['target']
        affected = rows.get(target, upstream.get(target))
        if affected is None:
            continue
        action_refs = set(affected.get('action_refs', ()))
        if affected in draft['actions']:
            action_refs.add(target)
        related = {row['target_id']: row for row in links if action_refs.intersection(row['action_refs'])}
        action_refs.update(ref for row in related.values() for ref in row['action_refs'])
        for ref in sorted(action_refs):
            if ref in rows:
                related[ref] = rows[ref]
        if affected in draft['specialist_dispositions'] and affected['target'] in upstream:
            related[affected['target']] = upstream[affected['target']]
        for row in draft['specialist_dispositions']:
            if row['target'] == target:
                related[row['target_id']] = row
        related.pop(target, None)
        match_ids = {ref for row in (affected, *related.values())
                     for ref in (row.get('pharmacy_match') or {}).get('check_targets', ())}
        targets = [row for row in context['pharmacy_targets']
                   if row.get('action_ref') in action_refs or row['id'] in match_ids]
        rx_ids = match_ids | {row['id'] for row in targets}
        checks = [row for row in context['pharmacy_checks'] if row['target'] in rx_ids]
        source_ids = set(_sources_in([finding, affected, *related.values(), *targets, *checks]))
        focus.append({
            'finding_id': finding['finding_id'], 'affected': affected, 'related_items': list(related.values()),
            'pharmacy_targets': targets, 'pharmacy_checks': checks,
            'patient_spans': [row for row in context['patient_spans'] if row['id'] in source_ids],
            'evidence': [row for row in context['evidence'] if row['id'] in source_ids],
        })
    return focus


@dataclass(frozen=True)
class RevisionReason:
    key: str
    statement: str
    p_refs: tuple[str, ...]
    e_refs: tuple[str, ...] = ()


@dataclass(frozen=True)
class ActionRevisionBinding:
    action_id: str
    finding_index: int
    prerequisites: tuple[tuple[str, str], ...]
    rationale_options: tuple[RevisionReason, ...]
    p_refs: tuple[str, ...]
    e_refs: tuple[str, ...]

    @property
    def finding_id(self):
        return finding_id(self.finding_index)


class ScopedActionRevision:
    def __init__(self, initial, findings, bindings):
        self.initial = initial.model_copy(deep=True)
        self.bindings = tuple(bindings)
        self.positions = {action.action_id: i for i, action in enumerate(initial.actions)}
        if (not self.bindings or len(self.positions) != len(initial.actions)
                or len({binding.action_id for binding in self.bindings}) != len(self.bindings)
                or len({binding.finding_id for binding in self.bindings}) != len(self.bindings)):
            raise ValueError('scope must specify distinct original actions and findings')
        for binding in self.bindings:
            action = self.initial.actions[self.positions[binding.action_id]]
            if (findings[binding.finding_index].target != f'actions/{self.positions[binding.action_id]}'
                    or action.intent not in {'consider', 'conditional'}
                    or not binding.prerequisites or not binding.rationale_options or not binding.p_refs):
                raise ValueError('scope must bind an actionable original and its finding to sourced conditions')

    def wire_model(self, contract):
        fields = {}
        for binding in self.bindings:
            reasons = binding.rationale_options
            p_refs = set(binding.p_refs).union(*(reason.p_refs for reason in reasons))
            e_refs = set(binding.e_refs).union(*(reason.e_refs for reason in reasons))
            if not p_refs <= contract.patient or not e_refs <= contract.evidence or not e_refs:
                raise ValueError('action replacement sources must be present in this request')
            size = len(binding.prerequisites)
            prerequisites = distinct_list(Literal[tuple(key for key, _ in binding.prerequisites)])
            rationale = distinct_list(Literal[tuple(reason.key for reason in reasons)])
            replacement = create_model(f'{binding.action_id}Replacement', __base__=WireModel,
                prerequisites=(prerequisites, Field(min_length=size, max_length=size)),
                rationale=(rationale, Field(min_length=1, max_length=len(reasons))),
                p_refs=(distinct_list(Literal[tuple(sorted(p_refs))]),
                        Field(min_length=len(binding.p_refs), max_length=len(p_refs))),
                e_refs=(distinct_list(Literal[tuple(sorted(e_refs))]),
                        Field(min_length=len(binding.e_refs), max_length=len(e_refs))))
            fields[binding.action_id] = (replacement, ...)
        replacements = create_model('ActionReplacements', __base__=WireModel, **fields)
        return create_model('ScopedActionRevision', __base__=WireModel, actions=(replacements, ...))

    def decode(self, value):
        edits = []
        for binding in self.bindings:
            index = self.positions[binding.action_id]
            original = self.initial.actions[index]
            submitted = getattr(value.actions, binding.action_id)
            prerequisites = dict(binding.prerequisites)
            if len(submitted.prerequisites) != len(prerequisites) or set(submitted.prerequisites) != prerequisites.keys():
                raise OutputValidationError(f'{binding.action_id} must retain each safety prerequisite exactly once')
            if len(set(submitted.rationale)) != len(submitted.rationale):
                raise OutputValidationError(f'{binding.action_id} repeats a rationale statement')
            options = {reason.key: reason for reason in binding.rationale_options}
            reasons = [options[key] for key in submitted.rationale]
            if (set(submitted.p_refs) != set(binding.p_refs).union(*(reason.p_refs for reason in reasons))
                    or set(submitted.e_refs) != set(binding.e_refs).union(*(reason.e_refs for reason in reasons))):
                raise OutputValidationError(f'{binding.action_id} requires exactly the sources for its conditions and selected rationale')
            replacement = MDTAction.model_validate(original.model_dump(mode='json') | {
                # The canonical unresolved marker is reserved for actions without source bindings.
                # These source-backed prerequisites still require a same-draft independent review.
                'intent': 'conditional', 'source_status': None,
                'rationale': '；'.join(reason.statement.rstrip('。') for reason in reasons) + '。',
                'prerequisites': [*original.prerequisites, *(prerequisites[key] for key in submitted.prerequisites)],
                'p_refs': submitted.p_refs, 'e_refs': submitted.e_refs,
            })
            edits.append(DraftEdit[MDTAction](
                index=index, replacement=replacement, finding_indices=[binding.finding_index],
                reason=f'落实 {binding.finding_id} 对本行动的安全前提与来源核对。'))
        return DraftRevision(actions=edits)

    def accept(self, revision, validate_draft):
        allowed = {'intent', 'source_status', 'rationale', 'prerequisites', 'p_refs', 'e_refs'}
        original = self.initial.model_dump(mode='json')
        revised = MDTDraft.model_validate(apply_revision(self.initial, revision).model_dump(mode='json'))
        final = revised.model_dump(mode='json')
        positions = {self.positions[binding.action_id] for binding in self.bindings}
        if (len(final['actions']) != len(original['actions'])
                or any(final[key] != original[key] for key in final if key != 'actions')
                or {i for i, (before, after) in enumerate(zip(original['actions'], final['actions']))
                    if before != after} != positions
                or any({k for k in before.keys() | after.keys() if before.get(k) != after.get(k)} - allowed
                       for i in positions for before, after in [(original['actions'][i], final['actions'][i])])):
            raise OutputValidationError('revision changed content outside its action replacement scope')
        validate_draft(revised)
        return revised
