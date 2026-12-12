"""Deterministic assembly from Chair semantics to the canonical MDT draft."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
from typing import Literal

from .chair_schema import ChairAction, ChairAdoptedAction, ChairDependency, ChairSynthesis, CoordinatedAction
from .semantic import action_identity_findings, dependency_back_edges
from .models import (
    AssessmentItem,
    DraftAssessment,
    MDTAction,
    MDTDecisionGap,
    MDTDraft,
    PatientFinding,
    SequenceStep,
    SpecialistDifference,
    SpecialistDisposition,
    StrictModel,
)
from .pharmacy import explicit_procedure_scope
from .validation import Problem


class AssemblyResult(StrictModel):
    draft: MDTDraft
    action_mapping: dict[str, str]
    provenance: dict[str, Literal['inherited', 'direct', 'unresolved']]
    adopted_from: dict[str, str]


def _ordered_unique(values):
    return list(dict.fromkeys(values))


def _original_values(value):
    if isinstance(value, dict):
        return {key: _original_values(child) for key, child in value.items() if key != 'source_id'}
    if isinstance(value, list):
        return [_original_values(child) for child in value]
    return value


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

    # Runtime supplies the references present in its exact visible projection.
    # Read their full accepted values without using the projected text for inheritance.
    source_paths = payload.get('source_paths', derived_paths)
    for ref, path in source_paths.items():
        if derived_paths.get(ref) != path:
            raise ValueError(f'conflicting canonical path for S reference: {ref}')
    return {ref: objects[ref] for ref in source_paths}, source_paths, completed_roles


def _judgments(payload, objects, source_paths, completed_roles):
    result = {}
    sources = set()
    for row in payload.get('independent_judgments', []):
        key = row['judgment_key']
        if key in result:
            raise ValueError(f'duplicate judgment_key: {key}')
        ref = row['source_ref']
        if ref not in objects:
            raise ValueError(f'unknown S reference: {ref}')
        if ref not in source_paths:
            raise ValueError(f'missing canonical path for S reference: {ref}')
        role, path = row['role'], source_paths[ref]
        if ref in sources or role not in completed_roles or not path.startswith(f'specialists/{role}/'):
            raise ValueError('invalid independent judgment registry binding')
        sources.add(ref)
        result[key] = {'source_ref': ref, 'role': role, 'path': path}
    return result


def chair_binding(payload):
    objects, source_paths, completed_roles = _index_sources(payload)
    return objects, _judgments(payload, objects, source_paths, completed_roles)


def chair_binding_problems(candidate, judgments, sources):
    """Check independently readable submitted relationships against the frozen registry."""
    dispositions = candidate.get('specialist_dispositions')
    seen_judgments = set()
    for index, row in enumerate(dispositions if isinstance(dispositions, list) else ()):
        if not isinstance(row, dict):
            continue
        path = ('specialist_dispositions', index)
        key = row.get('judgment_key')
        judgment = judgments.get(key) if isinstance(key, str) else None
        if isinstance(key, str) and judgment is None:
            yield Problem((*path, 'judgment_key'), f'unknown judgment_key: {key}', category='assembly')
        elif judgment is not None:
            if key in seen_judgments:
                yield Problem((*path, 'judgment_key'), f'duplicate disposition for judgment_key: {key}',
                              category='assembly')
            seen_judgments.add(key)

        related = row.get('related_judgment_keys')
        if not isinstance(related, list) or not related or any(not isinstance(item, str) for item in related):
            continue
        unknown = dict.fromkeys(item for item in related if item not in judgments)
        if unknown:
            yield Problem((*path, 'related_judgment_keys'), 'unknown related judgment_key: ' + ', '.join(unknown),
                          category='assembly')
        elif judgment is not None and row.get('difference') is not None:
            if all(judgments[item]['role'] == judgment['role'] for item in related):
                yield Problem((*path, 'related_judgment_keys'),
                              f'difference requires distinct completed roles: {key}', category='assembly')

    actions = candidate.get('actions')
    seen_proposals = set()
    for index, row in enumerate(actions if isinstance(actions, list) else ()):
        if not isinstance(row, dict) or not isinstance(row.get('adopt_judgment_key'), str):
            continue
        key = row['adopt_judgment_key']
        path = ('actions', index)
        judgment = judgments.get(key)
        if judgment is None or judgment['path'].split('/')[2:3] != ['proposed_actions']:
            yield Problem((*path, 'adopt_judgment_key'), f'unknown adoptable judgment_key: {key}',
                          isolate=path, category='assembly')
        elif judgment['path'] in seen_proposals:
            yield Problem((*path, 'adopt_judgment_key'), f'duplicate adopted judgment_key: {key}',
                          isolate=path, category='assembly')
        else:
            seen_proposals.add(judgment['path'])
            source = judgment['source_ref']
            for finding in action_identity_findings(sources[source]):
                if finding['status'] == 'REJECT':
                    yield Problem((*path, 'adopt_judgment_key'),
                                  f"Adopted source {source} has malformed {finding['path']}.",
                                  isolate=path, category=finding['code'])


def _action_graph(actions):
    keys = [action.action_key for action in actions]
    if len(keys) != len(set(keys)):
        raise ValueError('duplicate action_key')
    known = set(keys)
    dependencies = {}
    for action in actions:
        deps = action.dependency.after if action.dependency else []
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
            relation = ChairDependency.model_construct(after=list(dependencies))
            rows.append(CoordinatedAction.model_construct(action_key=key, dependency=relation))
        return rows
    return [action if isinstance(action, CoordinatedAction) else
            (ChairAdoptedAction if isinstance(action, dict) and 'adopt_judgment_key' in action else
             ChairAction).model_validate(action) for action in actions]


def dependency_isolation_closure(actions: Iterable[CoordinatedAction] | Mapping[str, Iterable[str]], isolated_keys):
    """Return rejected actions and every transitive dependent, never independent siblings."""
    # A mapping describes rejected rows. Follow readable edges even when an endpoint or cycle was invalid.
    dependencies = actions if isinstance(actions, Mapping) else _action_graph(_coerce_actions(actions))
    known = set(dependencies)
    roots = set(isolated_keys)
    unknown = roots - known
    if unknown:
        raise ValueError(f'unknown action_key to isolate: {sorted(unknown)[0]}')
    children = {key: [] for key in known}
    for child, parents in dependencies.items():
        for parent in parents:
            if parent not in known:
                continue
            children[parent].append(child)
    closure = set(roots)
    pending = list(roots)
    while pending:
        for child in children[pending.pop()]:
            if child not in closure:
                closure.add(child)
                pending.append(child)
    return closure


def isolate_actions(actions: Iterable[CoordinatedAction], isolated_keys):
    """Preserve independent siblings; an empty result needs a fresh Chair decision."""
    rows = _coerce_actions(actions)
    closure = dependency_isolation_closure(rows, isolated_keys)
    retained = [action for action in rows if action.action_key not in closure]
    if rows and not retained:
        raise ValueError('all actions were isolated; an explicit Chair decision is required, not automatic no-action')
    return retained


def observation_signature(finding, fields=PatientFinding.model_fields.keys() - {'p_refs'}):
    # Specialty rows may add detail to the shared patient observation.
    return json.dumps(finding.model_dump(mode='json', include=fields), ensure_ascii=False,
                      sort_keys=True, separators=(',', ':'))


def disputed_observation(finding, observations, *, require_shared_source=True):
    if not isinstance(finding, (PatientFinding, AssessmentItem)) or not finding.p_refs:
        return False
    for original in observations:
        if finding.statement.strip() != original.statement.strip():
            continue
        if require_shared_source and set(finding.p_refs).isdisjoint(original.p_refs):
            continue
        if not isinstance(original, PatientFinding) and set(getattr(finding, 'e_refs', ())) != set(original.e_refs):
            continue
        if isinstance(finding, PatientFinding):
            if isinstance(original, PatientFinding):
                fields = (type(finding).model_fields.keys() & type(original).model_fields.keys()) - {
                    'statement', 'p_refs', 'certainty', 'observation_date', 'date_precision',
                }
                # Missing qualifiers do not turn an exact repetition from the same
                # source into a distinct observation. Explicitly different ones do.
                if any(getattr(finding, field) and getattr(original, field)
                       and getattr(finding, field) != getattr(original, field) for field in fields):
                    continue
                date, original_date = finding.observation_date, original.observation_date
                if date and original_date and not (date.startswith(original_date) or original_date.startswith(date)):
                    continue
            elif any(value and value not in finding.statement for value in (finding.observation_date,
                       finding.comparison_target, finding.anatomical_compartment)):
                continue
        return True
    return False


def _inherited_timeline(payload, visible_sources):
    rows = []
    for record in payload.get('upstream_opinions', []):
        if not isinstance(record, dict) or record.get('execution_status') != 'completed':
            continue
        opinion = record.get('opinion')
        if not isinstance(opinion, dict):
            continue
        for raw in opinion.get('patient_findings', []):
            if not isinstance(raw, dict):
                raise ValueError('upstream patient finding must be an object')
            if 'source_paths' in payload and raw.get('source_id') not in visible_sources:
                continue
            rows.append({key: value for key, value in raw.items() if key != 'source_id'})
    rows.extend(payload.get('prepared', {}).get('patient_findings', []))
    findings = {}
    for row in rows:
        finding = PatientFinding.model_validate(row)
        signature = observation_signature(finding)
        if retained := findings.get(signature):
            finding = finding.model_copy(update={'p_refs': _ordered_unique([*retained.p_refs, *finding.p_refs])})
        findings[signature] = finding
    return list(findings.values())


def assemble_chair_draft(synthesis, payload) -> AssemblyResult:
    synthesis = synthesis if isinstance(synthesis, ChairSynthesis) else ChairSynthesis.model_validate(synthesis)
    objects, judgments = chair_binding(payload)
    if problem := next(chair_binding_problems(synthesis.model_dump(mode='python'), judgments, objects), None):
        raise ValueError(problem.reason)
    dependencies = _action_graph(synthesis.actions)
    action_mapping = {action.action_key: f'A{index}' for index, action in enumerate(synthesis.actions, 1)}
    adopted_from = {}
    overview = synthesis.overall_assessment
    has_patient_source = bool(overview.p_refs)
    provenance = {'current_status/0': 'direct' if has_patient_source else 'unresolved'}
    current_status = [DraftAssessment(
        statement=overview.statement, p_refs=overview.p_refs, e_refs=overview.e_refs if has_patient_source else [],
        source_status=None if has_patient_source else 'unresolved',
    )]

    actions = []
    for index, action in enumerate(synthesis.actions):
        formal_id = action_mapping[action.action_key]
        if isinstance(action, ChairAdoptedAction):
            source = judgments[action.adopt_judgment_key]
            row = _original_values(objects[source['source_ref']])
            # Handoff omits defaults. Preserve the accepted scope rather than applying a legacy default.
            row.setdefault('pharmacy_procedure', None)
            adopted_from[formal_id] = source['path']
            provenance[f'actions/{index}'] = 'inherited'
        else:
            row = action.model_dump(exclude={'action_key', 'dependency'})
            if not action.p_refs:
                row.update(e_refs=[], source_status='unresolved')
            if action.procedure:
                row['pharmacy_procedure'] = ('invasive' if action.kind == 'surgery'
                                             else explicit_procedure_scope(action.procedure) or 'other')
            if action.components or action.procedure:
                row['pharmacy_change'] = '主席新增药物或操作意图，需核对当前适用范围。'
            provenance[f'actions/{index}'] = 'direct' if action.p_refs else 'unresolved'
        actions.append(MDTAction.model_validate({**row, 'action_id': formal_id}))

    sequence = []
    for action in synthesis.actions:
        dependency = action.dependency
        if dependency is None or not (dependency.condition or dependency.after):
            continue
        child = action_mapping[action.action_key]
        parents = [action_mapping[key] for key in dependencies[action.action_key]]
        statement = dependency.condition or '依据前置结果及各项实施条件，决定后续行动的启动或转向。'
        has_refs = bool(dependency.p_refs or dependency.e_refs)
        step = SequenceStep(
            statement=statement,
            p_refs=dependency.p_refs if has_refs else [], e_refs=dependency.e_refs if has_refs else [],
            source_status=None if has_refs else 'unresolved',
            action_ids=[child, *parents], directed=True if parents else None,
        )
        provenance[f'sequence/{len(sequence)}'] = 'direct' if has_refs else 'unresolved'
        sequence.append(step)

    dispositions, differences = [], []
    for index, disposition in enumerate(synthesis.specialist_dispositions):
        judgment = judgments[disposition.judgment_key]
        dispositions.append(SpecialistDisposition(
            target=judgment['path'],
            disposition=disposition.disposition,
            statement=disposition.rationale,
            p_refs=disposition.p_refs, e_refs=disposition.e_refs,
            source_status=None if disposition.p_refs or disposition.e_refs else 'unresolved',
        ))
        provenance[f'specialist_dispositions/{index}'] = (
            'direct' if disposition.p_refs or disposition.e_refs else 'unresolved')

        if disposition.difference is None:
            continue
        related = [judgments[key] for key in disposition.related_judgment_keys]
        involved = [judgment, *related]
        roles = _ordered_unique(row['role'] for row in involved)
        differences.append(SpecialistDifference(
            statement=disposition.difference,
            roles=roles,
            source_status='unresolved',
        ))
        provenance[f'specialist_differences/{len(differences) - 1}'] = 'unresolved'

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

    timeline = _inherited_timeline(payload, objects)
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
    return AssemblyResult(draft=draft, action_mapping=action_mapping, provenance=provenance, adopted_from=adopted_from)


assemble = assemble_chair_draft
