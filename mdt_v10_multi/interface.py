"""Request-local views. Storage and clinical review keep the canonical source paths."""
from __future__ import annotations

from copy import deepcopy
from uuid import uuid4

from .fields import handoff_dump
from .decision import DRAFT_SECTIONS, specialist_targets
from .pharmacy import action_targets


def finding_id(index):
    return f'F{index + 1:03d}'


def episode_response_views(payload):
    for record in payload.get('upstream_opinions', ()):
        if record['role'] == 'primary_oncology':
            episodes = (record.get('opinion') or {}).get('specialty_details', {}).get('episodes', ())
            for episode in episodes:
                yield from episode.get('responses', ())


def has_episode_response_ids(payload):
    return any('source_id' in response for response in episode_response_views(payload))


class LocalReferences:
    """A mapping belongs to one request's source snapshot. Never search by similar text."""
    def __init__(self, specialists=(), pharmacy=(), draft=None, *, prior=False, revision=False, revision_prefix=None,
                 pharmacy_prefix='', include_episode_responses=False):
        self.action_revision = None
        self.resolvable_findings = None
        self.by_path = {}
        self.by_id = {}
        self.specialists = specialists
        self.pharmacy = pharmacy
        self.action_labels = {}
        self.draft_actions = {action.action_id: action for action in draft.actions} if draft is not None else {}
        self.originals = {}
        for i, path in enumerate(specialist_targets(specialists, include_episode_responses=include_episode_responses), 1):
            self.add(path, f'S{i:03d}')
        for i, target in enumerate(pharmacy, 1):
            self.add(target.id, f'{pharmacy_prefix}RX{i:03d}')
        if draft is not None:
            prefix = 'prior.' if prior else ((revision_prefix or f'T{uuid4().hex[:10]}.') if revision else '')
            self.add('report', prefix + 'report')
            self.add('no_action_reason', prefix + 'no_action_reason')
            count = 0
            for field in DRAFT_SECTIONS:
                self.add(field, prefix + field)
                for i, item in enumerate(getattr(draft, field)):
                    count += 1
                    label = getattr(item, 'action_id', None) or f'D{count:03d}'
                    self.add(f'{field}/{i}', prefix + label)
                    self.originals.setdefault(field, {})[prefix + label] = i
                    if field == 'actions' and item.action_id is not None:
                        self.action_labels[item.action_id] = prefix + label

    def add(self, path, label):
        if path in self.by_path or label in self.by_id:
            raise ValueError('ambiguous local reference')
        self.by_path[path] = label
        self.by_id[label] = path

    def specialist_view(self, runs):
        result = []
        for run in runs:
            record = run.record.handoff()
            base = f'specialists/{run.record.role}'
            record['source_id'] = self.by_path[base]
            record['opinion'] = None
            if run.opinion:
                opinion = handoff_dump(run.opinion, exclude_none=True, exclude_defaults=True)
                for fields, prefix in ((opinion, base), (opinion.get('specialty_details', {}), base + '/specialty_details')):
                    for field, value in list(fields.items()):
                        path = f'{prefix}/{field}'
                        if isinstance(value, list):
                            fields[field] = [self._label(f'{path}/{i}', item, 'source_id')
                                             for i, item in enumerate(value)]
                        elif path in self.by_path:
                            fields[field] = self._label(path, value, 'source_id')
                for i, episode in enumerate(opinion.get('specialty_details', {}).get('episodes', ())):
                    path = f'{base}/specialty_details/episodes/{i}/responses'
                    if f'{path}/0' in self.by_path:
                        episode['responses'] = [self._label(f'{path}/{j}', item, 'source_id')
                                                for j, item in enumerate(episode['responses'])]
                self._label_parameters(opinion, base)
                record['opinion'] = opinion
            result.append(record)
        return result

    def _label_parameters(self, value, path):
        if isinstance(value, list):
            for index, item in enumerate(value):
                self._label_parameters(item, f'{path}/{index}')
            return
        if not isinstance(value, dict):
            return
        if path in self.by_path and {'name', 'value', 'conditions', 'e_refs'} <= set(value):
            value.update(self._label(path, value, 'source_id'))
            return
        for field, item in value.items():
            self._label_parameters(item, f'{path}/{field}')

    def _label(self, path, value, key):
        row = dict(value) if isinstance(value, dict) else {'value': value}
        if path.startswith('specialists/oncology_pharmacy/specialty_details/checks/'):
            row['target'] = self.by_path.get(row['target'], 'unbound')
        return {key: self.by_path[path], **row}

    def pharmacy_view(self, targets):
        rows = []
        for target in targets:
            row = handoff_dump(target, exclude_defaults=True, exclude_none=True)
            if target.action_path:
                owner, _, position = target.action_path.split('/')
                path = f'specialists/{owner}/proposed_actions/{position}'
                if path in self.by_path:
                    row['action_ref'] = self.by_path[path]
                elif owner.startswith('chair') and position in self.draft_actions:
                    # A revision preserves the action ID even when the medication, route
                    # or conditions change. Only label the exact assessed action scope.
                    if target in action_targets([self.draft_actions[position]], owner):
                        row['action_ref'] = self.action_labels[position]
            rows.append({'id': self.by_path[target.id], **row})
        return rows

    def checks_view(self, checks, *, compact=False):
        rows = []
        for check in checks:
            row = handoff_dump(check, exclude_defaults=True)
            row['target'] = self.by_path.get(check.target)
            if row['target'] is None:
                # Historical source checks can concern objects outside the current pharmacy scope.
                row['binding'] = 'unbound'
                row['recorded_status'] = check.status
                row['status'] = 'unsafe' if check.status == 'unsafe' else 'unreviewed'
            if compact and 'binding' not in row:
                original = next((path for run in self.specialists if run.opinion
                                 for path, original in self._check_sources(run) if original == check), None)
                if original is not None:
                    row = {'source_id': self.by_path[original], 'target': row['target'], 'status': row['status']}
            rows.append(row)
        return rows

    def _check_sources(self, run):
        if run.record.role != 'oncology_pharmacy':
            return
        for index, check in enumerate(run.opinion.specialty_details.checks):
            yield f'specialists/{run.record.role}/specialty_details/checks/{index}', check

    def chair_pharmacy_view(self, targets, opinions):
        source_medications = []
        for record in opinions:
            role = record['role']
            opinion = record.get('opinion')
            if role not in {'primary_oncology', 'oncology_pharmacy'} or not opinion:
                continue
            field = 'actual_medications' if role == 'primary_oncology' else 'reconciled_medications'
            for medication in opinion.get('specialty_details', {}).get(field, []):
                source_medications.append((role, {k: v for k, v in medication.items() if k != 'source_id'},
                                           medication['source_id']))
        rows = self.pharmacy_view(targets)
        for row in rows:
            reports = []
            for report in row.get('medication_reports', []):
                role = report['role']
                medication = handoff_dump(report['medication'], exclude_defaults=True, exclude_none=True) \
                    if hasattr(report['medication'], 'model_dump') else report['medication']
                matches = [source for source_role, original, source in source_medications
                           if source_role == role and original == medication]
                reports.append({'role': role, 'source_ref': matches[0]} if len(matches) == 1 else report)
            if reports:
                row['medication_reports'] = reports
        return rows

    def draft_view(self, draft):
        result = handoff_dump(draft)
        if draft.unresolved_items:
            result['unresolved_items'] = [item.notice() for item in draft.unresolved_items]
        for field in DRAFT_SECTIONS:
            for index, value in enumerate(result[field]):
                path = f'{field}/{index}'
                label = self.by_path.get(path)
                row = value if isinstance(value, dict) else {'value': value}
                if field == 'specialist_dispositions':
                    row['target'] = self.by_path.get(row['target'], 'unbound')
                if field == 'actions' and row.get('pharmacy_match'):
                    match = row['pharmacy_match']
                    match['check_targets'] = [self.by_path.get(k, 'unbound') for k in match['check_targets']]
                if field == 'actions':
                    row.pop('action_id', None)
                if field in ('sequence', 'decision_gaps'):
                    row['action_refs'] = [self.action_labels.get(key, 'unbound') for key in row.pop('action_ids')]
                row['target_id'] = label
                result[field][index] = row
        return result

    def findings_view(self, findings):
        return [{**handoff_dump(finding), 'target': self.by_path.get(finding.target, 'unbound'),
                 'finding_id': finding_id(i)} for i, finding in enumerate(findings)]

    def edits_view(self, edits, current):
        value = deepcopy(handoff_dump(edits, exclude_defaults=True))
        for field in DRAFT_SECTIONS:
            for edit in value.get(field, []):
                index = edit.pop('index')
                edit['target_id'] = self.by_path[f'{field}/{index}'] if index is not None else None
                if 'finding_indices' in edit:
                    edit['finding_ids'] = [finding_id(i) for i in edit.pop('finding_indices')]
                replacement = edit.get('replacement')
                if field == 'specialist_dispositions' and replacement:
                    replacement['target'] = self.by_path.get(replacement['target'], 'unbound')
                if field == 'actions' and replacement:
                    replacement.pop('pharmacy_match', None)
                    replacement['target_id'] = current.action_labels[replacement.pop('action_id')]
                if field in ('sequence', 'decision_gaps') and replacement:
                    replacement['action_refs'] = [current.action_labels[key] for key in replacement.pop('action_ids', [])]
        if 'no_action_reason_finding_indices' in value:
            value['no_action_reason_finding_ids'] = [finding_id(i) for i in value.pop('no_action_reason_finding_indices')]
        return value
