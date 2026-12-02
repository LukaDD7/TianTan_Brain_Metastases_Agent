"""Request-local views. Storage and clinical review keep the canonical source paths."""
from __future__ import annotations

from copy import deepcopy

from .decision import DRAFT_SECTIONS, specialist_targets
from .models import ClinicalRoles, TOOL_ARGUMENTS


def wire_schema(schema, stage):
    """Project the frozen storage types into the function parameters the role actually fills."""
    nodes = [schema, *schema.get('$defs', {}).values()]
    for node in nodes:
        props = node.get('properties', {})
        if not props:
            continue
        for key in ('pharmacy_match', 'pharmacy_review_status', 'unresolved_items'):
            props.pop(key, None)
        if node is schema and stage in ClinicalRoles:
            props.pop('role', None)
        if 'pharmacy_procedure' in props:
            risk = props.pop('pharmacy_procedure')
            risk.pop('description', None)
            props['procedure'] = {'anyOf': [{'type': 'object', 'additionalProperties': False,
                'properties': {'name': props['procedure'], 'pharmacy_risk': risk},
                'required': ['name', 'pharmacy_risk']}, {'type': 'null'}],
                'description': 'Actual procedure and its pharmaceutical risk together. Unknown name stays null.'}
        for old, new in (('finding_indices', 'finding_ids'), ('resolved_prior_findings', 'resolved_finding_ids'),
                         ('no_action_reason_finding_indices', 'no_action_reason_finding_ids')):
            if old in props:
                del props[old]
                props[new] = {'type': 'array', 'items': {'type': 'string', 'pattern': '^F[0-9]+$'},
                              'description': 'F identifiers attached to the relevant original findings.'}
        node['required'] = list(props)
    definitions = schema.get('$defs', {})
    definitions.pop('IsolatedItem', None)
    task = definitions.get('EvidenceTask')
    if task:
        fields = task['properties']
        branches = []
        for provider, specific in TOOL_ARGUMENTS.items():
            props = {k: v for k, v in fields.items() if k in {'role', 'query', 'p_refs'} | specific}
            props['provider'] = {'type': 'string', 'enum': [provider]}
            branches.append({'type': 'object', 'properties': props, 'required': list(props),
                             'additionalProperties': False})
        definitions['EvidenceTask'] = {'anyOf': branches}
    return schema


class LocalReferences:
    """A mapping belongs to one request's source snapshot. Never search by similar text."""
    def __init__(self, specialists=(), pharmacy=(), draft=None, *, prior=False):
        self.by_path = {}
        self.by_id = {}
        self.specialists = specialists
        self.pharmacy = pharmacy
        for i, path in enumerate(specialist_targets(specialists), 1):
            self.add(path, f'S{i:03d}')
        for i, target in enumerate(pharmacy, 1):
            self.add(target.id, f'RX{i:03d}')
        if draft is not None:
            prefix = 'prior.' if prior else ''
            self.add('report', prefix + 'report')
            self.add('no_action_reason', prefix + 'no_action_reason')
            count = 0
            for field in DRAFT_SECTIONS:
                self.add(field, prefix + field)
                for i, item in enumerate(getattr(draft, field)):
                    count += 1
                    label = getattr(item, 'action_id', None) or f'D{count:03d}'
                    self.add(f'{field}/{i}', prefix + label)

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
                opinion = run.opinion.model_dump(mode='json', exclude_none=True, exclude_defaults=True)
                for fields, prefix in ((opinion, base), (opinion.get('specialty_details', {}), base + '/specialty_details')):
                    for field, value in list(fields.items()):
                        path = f'{prefix}/{field}'
                        if isinstance(value, list):
                            fields[field] = [self._label(f'{path}/{i}', item, 'source_id')
                                             for i, item in enumerate(value)]
                        elif path in self.by_path:
                            fields[field] = self._label(path, value, 'source_id')
                record['opinion'] = opinion
            result.append(record)
        return result

    def _label(self, path, value, key):
        row = dict(value) if isinstance(value, dict) else {'value': value}
        if 'target' in row and isinstance(row['target'], str) and row['target'] in self.by_path:
            row['target'] = self.by_path[row['target']]
        return {key: self.by_path[path], **row}

    def pharmacy_view(self, targets):
        rows = []
        for target in targets:
            row = target.model_dump(mode='json', exclude={'id', 'action_path'}, exclude_defaults=True, exclude_none=True)
            if target.action_path:
                owner, _, position = target.action_path.split('/')
                path = f'specialists/{owner}/proposed_actions/{position}'
                if path in self.by_path:
                    row['action_ref'] = self.by_path[path]
                elif owner.startswith('chair') and position in self.by_id and self.by_id[position].startswith('actions/'):
                    row['action_ref'] = position
            rows.append({'id': self.by_path[target.id], **row})
        return rows

    def checks_view(self, checks):
        rows = []
        for check in checks:
            row = check.model_dump(mode='json', exclude_defaults=True)
            row['target'] = self.by_path.get(check.target)
            if row['target'] is None:
                # Historical source checks can concern objects outside the current pharmacy scope.
                row['binding'] = 'unbound'
                row['recorded_status'] = check.status
                row['status'] = 'unsafe' if check.status == 'unsafe' else 'unreviewed'
            rows.append(row)
        return rows

    def draft_view(self, draft, *, historical=False):
        result = draft.model_dump(mode='json')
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
                if not historical:
                    row['target_id'] = label
                result[field][index] = row
        return result

    def findings_view(self, findings):
        return [{**finding.model_dump(mode='json'), 'target': self.by_path.get(finding.target, 'unbound'),
                 'finding_id': f'F{i:03d}'} for i, finding in enumerate(findings, 1)]

    def edits_view(self, edits):
        value = deepcopy(edits.model_dump(mode='json', exclude_defaults=True))
        for field in DRAFT_SECTIONS:
            for edit in value.get(field, []):
                if 'finding_indices' in edit:
                    edit['finding_ids'] = [f'F{i+1:03d}' for i in edit.pop('finding_indices')]
                replacement = edit.get('replacement')
                if field == 'specialist_dispositions' and replacement:
                    replacement['target'] = self.by_path.get(replacement['target'], 'unbound')
                if field == 'actions' and replacement:
                    replacement.pop('pharmacy_match', None)
        if 'no_action_reason_finding_indices' in value:
            value['no_action_reason_finding_ids'] = [f'F{i+1:03d}' for i in value.pop('no_action_reason_finding_indices')]
        return value
