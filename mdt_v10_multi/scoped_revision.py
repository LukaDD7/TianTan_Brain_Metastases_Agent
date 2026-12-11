"""Build actionable revision context and preserve historical scoped replacements."""
from dataclasses import dataclass
from copy import deepcopy
from typing import Any, Literal, get_args

from pydantic import Field, create_model

from mdt_v10.llm import OutputValidationError

from .chair_assembly import disputed_observation
from .contract import attached_sources, distinct_list
from .decision import DRAFT_SECTIONS, apply_revision
from .fields import WireModel, rows_with_label
from .interface import episode_response_views, finding_id
from .models import DraftAssessment, DraftEdit, DraftRevision, MDTAction, MDTDraft, PatientFinding
from .validation import INLINE_REF


class RevisionEdit(WireModel):
    target: str = Field(description='Copy an item target_id or a literal new_ key, for example new_actions.')
    finding_ids: list[str] = Field(min_length=1)
    changes: dict[str, Any] | None = Field(description='Only the changed fields. Null withdraws an existing item.')
    reason: str | None = Field(default=None, min_length=1, description='Additional clinical rationale, if needed.')


class LocalRevision(WireModel):
    edits: list[RevisionEdit] = Field(min_length=1)


HISTORICAL_CONTEXT = ('draft', 'patient_spans', 'evidence', 'specialist_opinions', 'pharmacy')

# Only used to verify and decode historical replies.
ArchivedRevisionEdit = create_model('RevisionEdit', __base__=RevisionEdit, reason=(str, Field(min_length=1)))
ArchivedLocalRevision = create_model(
    'LocalRevision', __base__=WireModel, edits=(list[ArchivedRevisionEdit], Field(min_length=1)),
)
HistoricalLocalRevision = create_model(
    'LocalRevision', __base__=WireModel,
    edits=(list[ArchivedRevisionEdit], Field(default_factory=list)),
    context_request=(list[Literal['patient_spans', 'evidence', 'draft', 'specialist_opinions', 'pharmacy']],
                     Field(default_factory=list, description='Request supporting context before submitting any edits.')),
)


def is_revision_finding(finding):
    return finding.scope == 'decision' and not finding.target.startswith('withdrawn/')


class RevisionScope:
    """Targeted edits against the draft and sources sent with this request."""

    def __init__(self, payload, refs, *, historical_context=None):
        self.payload, self.refs = deepcopy(payload), refs
        historical = historical_context is not None
        self.archived_scope = historical or self.payload.get('archived_revision_scope', False)
        self.schema = (HistoricalLocalRevision if historical
                       else ArchivedLocalRevision if self.archived_scope else LocalRevision)
        draft = self.payload['draft_to_revise']
        for action in draft['actions']:
            risk = action.pop('pharmacy_procedure', None)
            if action.get('procedure') is not None or risk is not None:
                action['procedure'] = {'name': action.get('procedure'), 'pharmacy_risk': risk}
        self.items = {row['target_id']: row for section in DRAFT_SECTIONS for row in draft[section]}
        self.additions = {f'new_{section}': section for section in DRAFT_SECTIONS}
        self.findings = [row for row in self.payload['findings'] if row['scope'] == 'decision'
                         and (row['repairable_with_current_sources'] if self.archived_scope
                              else row['target'] in refs.by_id)]
        self.no_action = refs.by_path['no_action_reason']
        self.view = self._historical_view(historical_context) if historical else self._full_view()

    def _item_view(self, label, row):
        return {**{key: val for key, val in row.items() if val not in (None, [], {}, '')},
                'section': self.refs.by_id[label].split('/')[0]}

    def _full_view(self):
        draft = self.payload['draft_to_revise']
        return {
            'findings': self.findings,
            'other_findings': [row for row in self.payload['findings'] if row not in self.findings],
            'items': [self._item_view(label, row) for label, row in self.items.items()],
            'additions': self.additions,
            'no_action_reason': {'target_id': self.no_action, 'statement': draft['no_action_reason']},
            'unresolved_items': draft.get('unresolved_items', []),
            **{name: self.payload[name] for name in (
                'clinical_as_of', 'knowledge_cutoff', 'patient_spans', 'evidence', 'upstream_opinions',
                'pharmacy_targets', 'pharmacy_checks', 'prepare_limitations', 'missing_opinions',
                'upstream_isolated_items', 'synthesis_mode', 'medication_exposure_note') if name in self.payload},
        }

    def _historical_view(self, expanded):
        """Rebuild the archived sparse view for the specific dispatch being replayed."""
        draft = self.payload['draft_to_revise']
        upstream = dict(rows_with_label(self.payload['upstream_opinions'], 'source_id'))
        active = {row['finding_id'] for row in self.findings}
        focus = [row for row in self.payload['revision_focus'] if row['finding_id'] in active]
        items, opinions, targets, checks, associations = {}, {}, {}, {}, []
        for row in focus:
            linked = []
            for item in (row['affected'], *row['related_items']):
                if label := item.get('target_id'):
                    items[label] = self.items[label]
                else:
                    label = item['source_id']
                    opinions[label] = item
                linked.append(label)
            associations.append({'finding_id': row['finding_id'], 'related': list(dict.fromkeys(linked))})
            targets.update((item['id'], item) for item in row['pharmacy_targets'])
            checks.update((item['target'], item) for item in row['pharmacy_checks'])
        for finding in self.findings:
            section = self.refs.by_id.get(finding['target'])
            if section in DRAFT_SECTIONS:
                items.update((item['target_id'], item) for item in draft[section])
        if 'draft' in expanded:
            items.update(self.items)
        action_ids = set(items).intersection(self.refs.action_labels.values())
        for section in ('sequence', 'decision_gaps'):
            for row in draft[section]:
                if action_ids.intersection(row['action_refs']):
                    items.setdefault(row['target_id'], row)
        for row in tuple(items.values()):
            for ref in row.get('action_refs', ()):
                if ref in self.items:
                    items.setdefault(ref, self.items[ref])
            if self.refs.by_id[row['target_id']].startswith('specialist_dispositions/'):
                source = row['target']
                if source in upstream:
                    opinions.setdefault(source, upstream[source])
        if 'specialist_opinions' in expanded:
            opinions.update((row['source_id'], row) for row in self.payload['upstream_opinions'])
        if 'pharmacy' in expanded:
            targets.update((item['id'], item) for item in self.payload['pharmacy_targets'])
            checks.update((item['target'], item) for item in self.payload['pharmacy_checks'])
        source_ids = set(_sources_in([self.findings, list(items.values()), list(opinions.values()),
                                      list(targets.values()), list(checks.values())]))
        return {
            'findings': self.findings, 'related_items': associations,
            'items': [self._item_view(label, row) for label, row in items.items()],
            'additions': self.additions,
            'no_action_reason': {'target_id': self.no_action, 'statement': draft['no_action_reason']},
            'available_context': [name for name in HISTORICAL_CONTEXT if name not in expanded],
            'specialist_items': list(opinions.values()), 'pharmacy_targets': list(targets.values()),
            'pharmacy_checks': list(checks.values()),
            **{name: self.payload[name] for name in ('clinical_as_of', 'knowledge_cutoff')},
            **{name: [row for row in self.payload[name] if name in expanded or row['id'] in source_ids]
               for name in ('patient_spans', 'evidence')},
        }

    @staticmethod
    def replacement_model(section, full_wire):
        edit_type, = get_args(full_wire.model_fields[section].annotation)
        return next(t for t in get_args(edit_type.model_fields['replacement'].annotation)
                    if t is not type(None))

    def fields_for(self, section, full_wire):
        if section in {'uncertainties', 'no_action_reason'}:
            return {'value' if section == 'uncertainties' else 'statement'}
        return set(self.replacement_model(section, full_wire).model_fields)

    def request_view(self, full_wire):
        action = self.replacement_model('actions', full_wire)
        parameter, = get_args(action.model_fields['parameters'].annotation)
        action_choices = {} if self.archived_scope else {'action_kinds': list(get_args(action.model_fields['kind'].annotation))}
        return {
            **self.view,
            **action_choices,
            'editable_fields': {section: sorted(self.fields_for(section, full_wire)) for section in DRAFT_SECTIONS},
            'action_parameter_fields': {
                name: {'required': field.is_required(), 'description': field.description}
                for name, field in parameter.model_fields.items()
            },
        }

    def repair_view(self, candidate, issues):
        tasks = {}
        for index, issue in enumerate(issues, 1):
            section, *path = issue.path
            task = {'section': section, 'reason': issue.reason}
            if issue.dependent_rows:
                task['affected_items'] = [self.refs.by_path[f'{section}/{i}'] for i in issue.dependent_rows]
            elif path:
                row = candidate[section][path[0]]
                task.update(target=row['target_id'] or f'new_{section}', finding_ids=row.get('finding_ids', []))
                value = row
                for key in path[1:]:
                    value = value.get(key) if isinstance(value, dict) else value[key]
                if issue.members:
                    value = {key: value.get(key) for key in issue.members}
                elif path[1:] == ['replacement'] and isinstance(value, dict) and row['target_id']:
                    original = self.items[row['target_id']]
                    task['changes'] = {key: content for key, content in value.items() if original.get(key) != content}
                if issue.category == 'required_source':
                    original = self.items.get(row['target_id'], {})
                    task['changes'] = {key: content for key, content in row['replacement'].items()
                                       if original.get(key) != content}
                if 'changes' not in task:
                    task['value'] = value
                fields = path[2:] if path[1:2] == ['replacement'] and path[2:] else path[1:]
                task['fields'] = list(issue.members) or fields
            else:
                task['value'] = candidate.get(section)
            tasks[f'edit_{index}'] = task
        return {'allowed_fields': tasks}

    def expand(self, raw, full_wire):
        submission = self.schema.model_validate(raw)
        if getattr(submission, 'context_request', None):
            raise OutputValidationError('Archived first reply requested more context without submitting clinical edits.')
        if not submission.edits:
            raise OutputValidationError('No clinical edits submitted for the available findings.')
        visible = {row['target_id'] for row in self.view['items']}
        linked_actions = visible | {ref for row in self.view['items'] for ref in row.get('action_refs', [])}
        sources = set(attached_sources(self.view.get('upstream_opinions', self.view.get('specialist_items', []))))
        findings = {row['finding_id'] for row in self.findings}
        seen, expanded, errors = set(), {}, []
        for edit in submission.edits:
            target, changes = edit.target, edit.changes
            if self.archived_scope and len(set(edit.finding_ids)) != len(edit.finding_ids):
                errors.append(f'{target}: use distinct findings from this request')
                continue
            finding_ids = list(dict.fromkeys(edit.finding_ids))
            if not set(finding_ids) <= findings:
                errors.append(f'{target}: use findings from this request')
                continue
            if target in seen:
                errors.append(f'{target}: combine changes to this item in one edit')
                continue
            if target not in self.additions:
                seen.add(target)
            if target == self.no_action:
                if not changes or set(changes) != {'statement'} or not changes['statement']:
                    errors.append(f'{target}: supply a changed statement')
                    continue
                expanded.update(no_action_reason=changes['statement'], no_action_reason_finding_ids=finding_ids)
                continue
            original = self.items[target] if target in visible else None
            section = self.refs.by_id[target].split('/')[0] if original else self.additions.get(target)
            if section is None or (changes is None and original is None) or changes == {}:
                errors.append('Identify an item shown in the draft or an available addition and supply its changes.')
                continue
            replacement = None
            if changes is not None:
                if not self.archived_scope and section == 'actions' and changes.get('pharmacy_review_status') in get_args(
                        MDTAction.model_fields['pharmacy_review_status'].annotation):
                    # Older replies can echo a valid status. Pharmacy recomputes it after merging.
                    changes = {key: val for key, val in changes.items() if key != 'pharmacy_review_status'}
                allowed = self.fields_for(section, full_wire)
                if extra_fields := changes.keys() - allowed:
                    keys = sorted({key if key.isascii() and key.isidentifier() and len(key) <= 48
                                   else '<non-field key>' for key in extra_fields})
                    errors.append(f'{target}: remove {", ".join(keys)} from changes. '
                                  f'Use only editable_fields for {section}.')
                    continue
                if 'target' in changes and (not isinstance(changes['target'], str) or changes['target'] not in sources):
                    errors.append(f'{target}: use a specialist item shown in this request')
                    continue
                if (self.schema is HistoricalLocalRevision and isinstance(changes.get('action_refs'), list)
                        and any(isinstance(ref, str) and ref in self.refs.action_labels.values()
                                and ref not in linked_actions for ref in changes['action_refs'])):
                    errors.append(f'{target}: use linked items shown in the archived request')
                    continue
                replacement = {key: val for key, val in (original or {}).items() if key in allowed} | changes
                if section == 'actions' and 'procedure' in changes:
                    procedure = changes['procedure']
                    if isinstance(procedure, dict):
                        replacement['procedure'] = {**((original or {}).get('procedure') or {}), **procedure}
                    elif procedure is not None:
                        errors.append(f'{target}: supply a procedure object with changed fields or null')
                        continue
                if section == 'uncertainties':
                    replacement = replacement['value']
            reason = edit.reason if edit.reason is not None else '已关联本次独立审核的修订要求。'
            expanded.setdefault(section, []).append({'target_id': target if original else None, 'replacement': replacement,
                                                      'finding_ids': finding_ids, 'reason': reason})
        if errors:
            raise OutputValidationError('; '.join(errors))
        if self.archived_scope:
            return expanded
        added_actions = [edit['replacement'] for edit in expanded.get('actions', ()) if edit['target_id'] is None]
        if len(added_actions) == 1:
            action, = added_actions
            key = action.get('action_key')
            if key is None:
                action['action_key'] = 'new_actions'
            elif isinstance(key, str):
                for section in ('sequence', 'decision_gaps'):
                    for edit in expanded.get(section, ()):
                        replacement = edit['replacement']
                        if replacement and isinstance(refs := replacement.get('action_refs'), list):
                            replacement['action_refs'] = [key if ref == 'new_actions' else ref for ref in refs]
        return expanded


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
    elif isinstance(value, str):
        yield from INLINE_REF.findall(value)


def revision_focus(draft, findings, context):
    """Place exact targets next to their dependencies using the existing request labels."""
    rows = dict(rows_with_label(draft, 'target_id'))
    upstream = dict(rows_with_label(context['upstream_opinions'], 'source_id'))
    labeled_responses = {row['source_id']: PatientFinding.model_validate(
        {key: value for key, value in row.items() if key != 'source_id'})
        for row in episode_response_views(context) if 'source_id' in row}
    links = [*draft['sequence'], *draft['decision_gaps']]
    actions = {row['target_id']: row for row in draft['actions']}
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
        if target in labeled_responses:
            source = labeled_responses[target]
            for section, model in (('current_status', DraftAssessment), ('timeline', PatientFinding)):
                for row in draft[section]:
                    observation = model.model_validate({key: value for key, value in row.items() if key != 'target_id'})
                    if disputed_observation(observation, [source], require_shared_source=False):
                        related[row['target_id']] = row
            for row in draft['specialist_dispositions']:
                if row['statement'].strip() == source.statement.strip():
                    related[row['target_id']] = row
        for ref in sorted(action_refs):
            if ref in rows:
                related[ref] = rows[ref]
        if target in actions:
            for row in draft['specialist_dispositions']:
                if row.get('target') in upstream and set(_sources_in(row)).intersection(_sources_in(affected)):
                    related.setdefault(row['target_id'], row)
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
