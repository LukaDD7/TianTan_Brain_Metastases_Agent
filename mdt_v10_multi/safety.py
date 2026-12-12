from __future__ import annotations

from mdt_v10.llm import OutputValidationError

from .content import chair_content_problems
from .models import ChairReadiness, ClinicalRoles, ReadinessBlocker
from .validation import LocalError, Problem, action_reason_problem, decision_content_problem


def assess_chair_readiness(specialists, pharmacy_targets, pharmacy_checks, *, authorized_not_applicable=()):
    blockers = []
    authorized = set(authorized_not_applicable)
    authorized_na = []
    by_role = {role: [run for run in specialists if run.record.role == role] for role in ClinicalRoles}
    target_ids = {target.id for target in pharmacy_targets}
    covered_targets = {check.target for check in pharmacy_checks}

    for role in ClinicalRoles:
        matches = by_role[role]
        if not matches:
            blockers.append(ReadinessBlocker(role=role, code='missing_record', detail='必需专科没有本次运行记录。'))
            continue
        if len(matches) != 1:
            blockers.append(ReadinessBlocker(role=role, code='duplicate_record', detail='同一专科存在多份本次运行记录。'))
            continue
        run = matches[0]
        record, opinion = run.record, run.opinion
        if opinion is not None and record.execution_status != opinion.execution_status:
            blockers.append(ReadinessBlocker(role=role, code='inconsistent_record', detail='执行记录与专科意见的适用状态不一致。'))
            continue
        if record.execution_status in {'failed', 'not_attempted'} or opinion is None:
            blockers.append(ReadinessBlocker(role=role, code='unavailable', detail='必需专科未完成合格交接；缺席不是阴性意见。'))
            continue
        if record.candidate_integrity != 'full' or record.isolated_items:
            blockers.append(ReadinessBlocker(role=role, code='partial_handoff', detail='必需专科只有部分交接或仍有隔离条目。'))
            continue
        if record.execution_status == 'not_applicable':
            allowed = role in authorized or (role == 'oncology_pharmacy' and not target_ids)
            if not allowed:
                blockers.append(ReadinessBlocker(role=role, code='unauthorized_not_applicable',
                                                 detail='该专科不适用状态未获本次运行授权，或仍有药学核对目标。'))
            elif role in authorized:
                authorized_na.append(role)
            continue

    if target_ids - covered_targets:
        blockers.append(ReadinessBlocker(role='oncology_pharmacy', code='pharmacy_coverage_missing',
                                         detail='存在实际药学目标，但没有逐一对应的核对记录。'))
    return ChairReadiness(final_ready=not blockers, blockers=blockers, pharmacy_target_count=len(target_ids),
                          authorized_not_applicable_roles=authorized_na)


def unresolved_draft_sources(draft):
    return [(section, index)
            for section in ('current_status', 'actions', 'sequence', 'specialist_differences', 'specialist_dispositions')
            for index, item in enumerate(getattr(draft, section)) if getattr(item, 'source_status', None) == 'unresolved']


def validate_draft_structure(draft, *, patient_text=None, previous=None):
    if not draft.current_status or any(not item.p_refs and getattr(item, 'source_status', None) != 'unresolved'
                                       for item in draft.current_status):
        raise OutputValidationError('current patient status requires original P references')
    ids = {action.action_id for action in draft.actions}
    if None in ids or len(ids) != len(draft.actions):
        raise OutputValidationError('every action must have a distinct local action_id such as A1')
    if not ids and any(step.action_ids for step in [*draft.sequence, *draft.decision_gaps]):
        raise OutputValidationError('actions is empty but sequence or gaps reference absent decisions. Supply the '
                                    'actual sourced actions and their local IDs, then link the sequence to them.')
    problems = list(chair_content_problems(draft, patient_text=patient_text))
    for rule in (decision_content_problem, action_reason_problem):
        if issue := rule(ids, draft.no_action_reason):
            problems.append(issue)
    graph = {action.action_id: {} for action in draft.actions}
    for field in ('sequence', 'decision_gaps'):
        for index, item in enumerate(getattr(draft, field)):
            minimum = (2 if item.directed else 1) if field == 'sequence' else 0
            if (len(item.action_ids) < minimum or set(item.action_ids) - ids
                    or len(set(item.action_ids)) != len(item.action_ids)):
                problems.append(Problem((field, index, 'action_ids'), f'{field}/{index} links {item.action_ids}; '
                    f'use distinct existing action IDs from {sorted(ids)}. '
                    'A directed step links the affected action first, followed by at least one prerequisite.', list[str]))
            elif minimum == 2:
                dependent, *parents = item.action_ids
                graph[dependent].update(dict.fromkeys(parents, (field, index, 'action_ids')))
    previous_edges = ({(row.action_ids[0], parent) for row in previous.sequence if row.directed
                       for parent in row.action_ids[1:]} if previous is not None else frozenset())
    from .semantic import dependency_back_edges
    for dependency, path in dependency_back_edges(graph, previous_edges=previous_edges):
        problems.append(Problem(path, f'Depending on {dependency} closes an action dependency cycle. '
                               'Link the affected action first and retain only valid prerequisites.',
                               list[str], category='dependency_cycle'))
    if problems:
        raise LocalError(*problems)
