"""Deterministic assembly from Chair semantics to the canonical MDT draft."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
from typing import Literal

from .chair_schema import ChairAction, ChairSynthesis
from .models import (
    AssessmentItem,
    MDTAction,
    MDTDecisionGap,
    MDTDraft,
    PatientFinding,
    SequenceStep,
    SpecialistDifference,
    SpecialistDisposition,
    StrictModel,
)


class AssemblyResult(StrictModel):
    draft: MDTDraft
    action_mapping: dict[str, str]
    provenance: dict[str, Literal['inherited', 'unresolved']]


def _ordered_unique(values):
    return list(dict.fromkeys(values))


def _source_union(objects, refs):
    patient, evidence = [], []

    def collect(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key == 'p_refs':
                    if not isinstance(child, list):
                        raise ValueError('S object p_refs must be a list')
                    patient.extend(child)
                elif key == 'e_refs':
                    if not isinstance(child, list):
                        raise ValueError('S object e_refs must be a list')
                    evidence.extend(child)
                else:
                    collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    for ref in refs:
        if ref not in objects:
            raise ValueError(f'unknown S reference: {ref}')
        if 'opinion' in objects[ref] and 'role' in objects[ref]:
            raise ValueError(f'whole specialist opinion cannot be used as an atomic basis: {ref}')
        collect(objects[ref])
    if any(not isinstance(ref, str) for ref in [*patient, *evidence]):
        raise ValueError('S object source references must be strings')
    return _ordered_unique(patient), _ordered_unique(evidence)


def _combined_sources(objects, refs):
    patient, evidence = [], []
    for ref in refs:
        p_refs, e_refs = _source_union(objects, [ref])
        patient.extend(p_refs)
        evidence.extend(e_refs)
    return _ordered_unique(patient), _ordered_unique(evidence)


def _index_sources(payload):
    objects, derived_paths = {}, {}

    def add(ref, value, path):
        if ref in objects:
            raise ValueError(f'duplicate S reference in upstream snapshot: {ref}')
        objects[ref] = value
        derived_paths[ref] = path

    def walk(value, path):
        if isinstance(value, dict):
            ref = value.get('source_id')
            if ref is not None:
                if not isinstance(ref, str):
                    raise ValueError('S source_id must be a string')
                add(ref, value, path)
            for key, child in value.items():
                if key != 'source_id':
                    walk(child, f'{path}/{key}')
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f'{path}/{index}')

    completed_roles = set()
    for record in payload.get('upstream_opinions', []):
        if not isinstance(record, dict) or not isinstance(record.get('role'), str):
            raise ValueError('each upstream opinion requires a role')
        role = record['role']
        base = f'specialists/{role}'
        if record.get('source_id') is not None:
            add(record['source_id'], record, base)
        opinion = record.get('opinion')
        if record.get('execution_status') == 'completed' and opinion is not None:
            completed_roles.add(role)
        walk(opinion, base)

    source_paths = dict(derived_paths)
    for ref, path in payload.get('source_paths', {}).items():
        if ref in source_paths and source_paths[ref] != path:
            raise ValueError(f'conflicting canonical path for S reference: {ref}')
        source_paths[ref] = path
    return objects, source_paths, completed_roles


def _judgments(payload, objects, source_paths):
    result = {}
    for row in payload.get('independent_judgments', []):
        key = row['judgment_key']
        if key in result:
            raise ValueError(f'duplicate judgment_key: {key}')
        ref = row['source_ref']
        if ref not in objects:
            raise ValueError(f'unknown S reference: {ref}')
        if ref not in source_paths:
            raise ValueError(f'missing canonical path for S reference: {ref}')
        result[key] = {'source_ref': ref, 'role': row['role'], 'path': source_paths[ref]}
    return result


def _action_graph(actions):
    keys = [action.action_key for action in actions]
    if len(keys) != len(set(keys)):
        raise ValueError('duplicate action_key')
    known = set(keys)
    dependencies = {}
    for action in actions:
        deps = action.depends_on
        if len(deps) != len(set(deps)):
            raise ValueError(f'duplicate dependency on {action.action_key}')
        if action.action_key in deps:
            raise ValueError(f'self dependency on {action.action_key}')
        unknown = set(deps) - known
        if unknown:
            raise ValueError(f'unknown action_key dependency: {sorted(unknown)[0]}')
        dependencies[action.action_key] = list(deps)

    visiting, visited = set(), set()

    def visit(key):
        if key in visiting:
            raise ValueError(f'action dependency cycle includes {key}')
        if key in visited:
            return
        visiting.add(key)
        for dependency in dependencies[key]:
            visit(dependency)
        visiting.remove(key)
        visited.add(key)

    for key in keys:
        visit(key)
    return dependencies


def _coerce_actions(actions):
    if isinstance(actions, Mapping):
        rows = []
        for key, dependencies in actions.items():
            rows.append(ChairAction.model_construct(action_key=key, depends_on=list(dependencies)))
        return rows
    return [action if isinstance(action, ChairAction) else ChairAction.model_validate(action) for action in actions]


def dependency_isolation_closure(actions: Iterable[ChairAction] | Mapping[str, Iterable[str]], isolated_keys):
    """Return rejected actions and every transitive dependent, never independent siblings."""
    rows = _coerce_actions(actions)
    dependencies = _action_graph(rows)
    known = set(dependencies)
    roots = set(isolated_keys)
    unknown = roots - known
    if unknown:
        raise ValueError(f'unknown action_key to isolate: {sorted(unknown)[0]}')
    children = {key: [] for key in known}
    for child, parents in dependencies.items():
        for parent in parents:
            children[parent].append(child)
    closure = set(roots)
    pending = list(roots)
    while pending:
        for child in children[pending.pop()]:
            if child not in closure:
                closure.add(child)
                pending.append(child)
    return closure


def isolate_actions(actions: Iterable[ChairAction], isolated_keys):
    """Preserve independent siblings; an empty result needs a fresh Chair decision."""
    rows = _coerce_actions(actions)
    closure = dependency_isolation_closure(rows, isolated_keys)
    retained = [action for action in rows if action.action_key not in closure]
    if rows and not retained:
        raise ValueError('all actions were isolated; an explicit Chair decision is required, not automatic no-action')
    return retained


def _inherited_timeline(payload):
    findings = []
    positions = {}
    for record in payload.get('upstream_opinions', []):
        if not isinstance(record, dict) or record.get('execution_status') != 'completed':
            continue
        opinion = record.get('opinion')
        if not isinstance(opinion, dict):
            continue
        for raw in opinion.get('patient_findings', []):
            if not isinstance(raw, dict):
                raise ValueError('upstream patient finding must be an object')
            values = {key: value for key, value in raw.items() if key != 'source_id'}
            finding = PatientFinding.model_validate(values)
            signature = json.dumps(finding.model_dump(mode='json', exclude={'p_refs'}),
                                   ensure_ascii=False, sort_keys=True, separators=(',', ':'))
            if signature in positions:
                index = positions[signature]
                retained = findings[index]
                findings[index] = retained.model_copy(update={
                    'p_refs': _ordered_unique([*retained.p_refs, *finding.p_refs])})
            else:
                positions[signature] = len(findings)
                findings.append(finding)
    return findings


def assemble_chair_draft(synthesis, payload) -> AssemblyResult:
    synthesis = synthesis if isinstance(synthesis, ChairSynthesis) else ChairSynthesis.model_validate(synthesis)
    objects, source_paths, completed_roles = _index_sources(payload)
    judgments = _judgments(payload, objects, source_paths)
    dependencies = _action_graph(synthesis.actions)
    action_mapping = {action.action_key: f'A{index}' for index, action in enumerate(synthesis.actions, 1)}
    provenance = {}

    overall = synthesis.overall_assessment
    p_refs, e_refs = _combined_sources(objects, overall.basis_refs)
    if not p_refs:
        raise ValueError('overall assessment requires at least one P reference')
    statement = overall.statement
    if statement is None:
        source = objects[overall.basis_refs[0]]
        statement = source.get('statement')
        if not isinstance(statement, str) or not statement.strip():
            raise ValueError('exact adoption requires an S object with a statement')
        provenance['current_status/0'] = 'inherited'
    else:
        provenance['current_status/0'] = 'unresolved'
    current_status = [AssessmentItem(statement=statement, p_refs=p_refs, e_refs=e_refs)]

    actions = []
    action_sources = {}
    for index, action in enumerate(synthesis.actions):
        p_refs, e_refs = _combined_sources(objects, action.basis_refs)
        if not p_refs:
            raise ValueError(f'action {action.action_key} requires at least one P reference')
        parameters = []
        for parameter in action.parameters:
            for ref in parameter.basis_refs:
                source = objects.get(ref)
                if not isinstance(source, dict) or not {'name', 'value', 'conditions', 'e_refs'} <= set(source):
                    raise ValueError(f'parameter {parameter.name} requires a parameter-level S basis')
            _, parameter_e_refs = _combined_sources(objects, parameter.basis_refs)
            if not parameter_e_refs:
                raise ValueError(f'parameter {parameter.name} requires an explicit E-supporting S basis')
            values = parameter.model_dump(exclude={'basis_refs'})
            parameters.append({**values, 'e_refs': parameter_e_refs})
        action_sources[action.action_key] = (p_refs, e_refs)
        row = {
            'action_id': action_mapping[action.action_key],
            'action': action.action,
            'rationale': action.rationale,
            'kind': action.kind,
            'intent': action.intent,
            'priority': action.priority,
            'prerequisites': list(action.prerequisites),
            'risks': list(action.risks),
            'alternatives': list(action.alternatives),
            'p_refs': p_refs,
            'e_refs': e_refs,
            'components': [component.model_dump() for component in action.components],
            'procedure': action.procedure.model_dump() if action.procedure is not None else None,
            'pharmacy_conditions': list(action.pharmacy_conditions),
            'parameters': parameters,
            'pharmacy_change': action.pharmacy_change,
        }
        actions.append(MDTAction.model_validate(row))
        provenance[f'actions/{index}'] = 'unresolved'

    sequence = []
    for action in synthesis.actions:
        if action.coordination is None:
            continue
        p_refs, e_refs = [], []
        for key in [action.action_key, *dependencies[action.action_key]]:
            own_p, own_e = action_sources[key]
            p_refs.extend(own_p)
            e_refs.extend(own_e)
        step = SequenceStep(
            statement=action.coordination,
            p_refs=_ordered_unique(p_refs),
            e_refs=_ordered_unique(e_refs),
            action_ids=[action_mapping[key] for key in [action.action_key, *dependencies[action.action_key]]],
        )
        provenance[f'sequence/{len(sequence)}'] = 'unresolved'
        sequence.append(step)

    dispositions, differences = [], []
    seen_judgments = set()
    for index, disposition in enumerate(synthesis.specialist_dispositions):
        key = disposition.judgment_key
        if key not in judgments:
            raise ValueError(f'unknown judgment_key: {key}')
        if key in seen_judgments:
            raise ValueError(f'duplicate disposition for judgment_key: {key}')
        seen_judgments.add(key)
        judgment = judgments[key]
        refs = list(disposition.basis_refs) if disposition.disposition == 'correct' else [
            judgment['source_ref'], *disposition.basis_refs,
        ]
        p_refs, e_refs = _combined_sources(objects, refs)
        dispositions.append(SpecialistDisposition(
            target=judgment['path'],
            disposition=disposition.disposition,
            statement=disposition.rationale,
            p_refs=p_refs,
            e_refs=e_refs,
        ))
        provenance[f'specialist_dispositions/{index}'] = 'unresolved'

        if disposition.difference is None:
            continue
        related = []
        for related_key in disposition.related_judgment_keys:
            if related_key not in judgments:
                raise ValueError(f'unknown related judgment_key: {related_key}')
            related.append(judgments[related_key])
        involved = [judgment, *related]
        roles = _ordered_unique(row['role'] for row in involved)
        if len(roles) < 2 or any(role not in completed_roles for role in roles):
            raise ValueError('difference requires distinct completed roles')
        difference_refs = ([] if disposition.disposition == 'correct' else [judgment['source_ref']])
        difference_refs.extend(row['source_ref'] for row in related)
        difference_refs.extend(disposition.basis_refs)
        diff_p, diff_e = _combined_sources(objects, difference_refs)
        differences.append(SpecialistDifference(
            statement=disposition.difference,
            roles=roles,
            p_refs=diff_p,
            e_refs=diff_e,
        ))
        provenance[f'specialist_differences/{len(differences) - 1}'] = 'unresolved'

    missing_judgments = set(judgments) - seen_judgments
    if missing_judgments:
        raise ValueError(f'missing dispositions for independent judgments: {sorted(missing_judgments)}')

    decision_gaps = []
    for issue in synthesis.unresolved_issues:
        if len(issue.action_keys) != len(set(issue.action_keys)):
            raise ValueError('duplicate action_key in unresolved issue')
        unknown = set(issue.action_keys) - action_mapping.keys()
        if unknown:
            raise ValueError(f'unknown action_key in unresolved issue: {sorted(unknown)[0]}')
        decision_gaps.append(MDTDecisionGap(
            missing_information=issue.missing_information,
            why_it_matters=issue.why_it_matters,
            how_to_obtain=issue.how_to_obtain,
            responsible_specialty=issue.responsible_specialty,
            decision_branch=issue.decision_branch,
            action_ids=[action_mapping[key] for key in issue.action_keys],
        ))
        provenance[f'decision_gaps/{len(decision_gaps) - 1}'] = 'unresolved'

    timeline = _inherited_timeline(payload)
    for index in range(len(timeline)):
        provenance[f'timeline/{index}'] = 'inherited'

    draft = MDTDraft(
        current_status=current_status,
        timeline=timeline,
        actions=actions,
        sequence=sequence,
        specialist_differences=differences,
        specialist_dispositions=dispositions,
        decision_gaps=decision_gaps,
        uncertainties=[],
        no_action_reason=synthesis.no_action_reason,
    )
    return AssemblyResult(draft=draft, action_mapping=action_mapping, provenance=provenance)


assemble = assemble_chair_draft
