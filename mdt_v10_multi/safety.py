from __future__ import annotations

import re
import unicodedata

from mdt_v10.dates import latest_date
from mdt_v10.llm import OutputValidationError

from .content import chair_content_problems
from .models import (
    ChairReadiness, ClinicalRoles, RadiationDetails, ReadinessBlocker, SpecialistSection, SpecialistStatus,
)
from .pharmacy import missing_surgical_target, undefined_regimen
from .validation import LocalError, Problem, action_reason_problem, decision_content_problem


TREATMENT = {'systemic', 'surgery', 'radiation', 'perioperative'}
NUMBER = r'[0-9]+(?:\.[0-9]+)?'
RANGE_SEPARATOR = r'\s*[-–—~～至]\s*'
QUANTITY = re.compile(rf'(?:[<>≤≥≈]=?\s*)?({NUMBER})(?:{RANGE_SEPARATOR}({NUMBER}))?')
UNIT_ALIASES = (
    ('month', 'months', '月', '个月'), ('week', 'weeks', '周'), ('day', 'days', '天', '日'),
    ('hour', 'hours', '小时'), ('gy', '戈瑞'), ('cgy', '厘戈瑞'), ('fraction', 'fractions', '次', '分次'),
    ('mg', '毫克'), ('mcg', 'μg', 'ug', '微克'), ('g', '克'), ('ml', '毫升'),
)
EXEC_PARAMETER = re.compile(
    r'\d+(?:\.\d+)?\s*(?:mg|mcg|[μµu]g|g(?!\s*/\s*l(?![a-z]))|mL|Gy|cGy|IU|U|fractions?|毫克|微克|克|毫升|戈瑞|次/日|次/天|分次)'
    r'(?![A-Za-z])|(?:停药|暂停|恢复|hold)\s*(?:前|后|for\s*)?\s*\d+\s*(?:天|小时|周|hours?|days?|weeks?)'
    r'|\d+\s*(?:天|小时|周)\s*(?:前|后)\s*(?:暂停|停药|恢复)', re.IGNORECASE,
)
DIRECTIVE = re.compile(r'\b(?:administer|apply|prescribe|give|start|hold|resume|take|deliver|execute)\b|'
                       r'应予|建议|给予|予以|口服|静滴|注射|开立|开始|维持|暂停|恢复|实施|安排|照射|给药')


def normalized_text(value):
    return unicodedata.normalize('NFKC', value or '').casefold()


def contains_exec_parameter(value):
    return bool(EXEC_PARAMETER.search(normalized_text(value)))


def has_unstructured_instruction(value):
    if isinstance(value, str):
        return any(DIRECTIVE.search(part) and contains_exec_parameter(part)
                   for part in re.split(r'[。；;\n]', normalized_text(value)))
    if isinstance(value, dict):
        return any(map(has_unstructured_instruction, value.values()))
    if isinstance(value, list):
        return any(map(has_unstructured_instruction, value))
    return False


def draft_has_unstructured_instruction(draft, patient):
    prose = draft.model_dump(exclude={'timeline', 'actions', 'sequence'})
    return (has_unstructured_instruction(prose)
            or observations_have_instruction(draft.timeline, patient)
            or any(contains_exec_parameter(step.statement) for step in draft.sequence))


def _parameter_has_numeric_support(parameter, evidence, *, require_unit):
    match = QUANTITY.fullmatch(normalized_text(parameter.value).strip())
    if not match:
        return False
    unit = normalized_text(parameter.unit).strip()
    if not unit and require_unit:
        return False
    aliases = next((aliases for aliases in UNIT_ALIASES if unit in aliases), (unit,))
    marker = '|'.join(re.escape(alias).replace(r'\ ', r'\s*') for alias in aliases)
    low, high = match.groups()
    quantity = re.escape(low) + (RANGE_SEPARATOR + re.escape(high) if high else '')
    unit_pattern = rf'\s*(?:{marker})(?![A-Za-z0-9/%]|\s*[/每])' if unit else ''
    pair = re.compile(rf'(?<![\d.]){quantity}(?![\d.]){unit_pattern}')
    return any(pair.search(normalized_text(evidence[ref].excerpt)) for ref in parameter.e_refs)


def assess_chair_readiness(specialists, pharmacy_targets, pharmacy_checks, *, authorized_not_applicable=(),
                           medication_exposure_verified=True):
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
    if not medication_exposure_verified:
        blockers.append(ReadinessBlocker(role='oncology_pharmacy', code='medication_exposure_unverified',
                                         detail='实际用药暴露范围仍待核对，空核对目标不代表没有用药暴露。'))
    return ChairReadiness(final_ready=not blockers, blockers=blockers, pharmacy_target_count=len(target_ids),
                          authorized_not_applicable_roles=authorized_na)


def unresolved_draft_sources(draft):
    return [(section, index)
            for section in ('current_status', 'actions', 'sequence', 'specialist_differences', 'specialist_dispositions')
            for index, item in enumerate(getattr(draft, section)) if getattr(item, 'source_status', None) == 'unresolved']


def validate_draft_structure(draft):
    if not draft.current_status or any(not item.p_refs and getattr(item, 'source_status', None) != 'unresolved'
                                       for item in draft.current_status):
        raise OutputValidationError('current patient status requires original P references')
    ids = {action.action_id for action in draft.actions}
    if None in ids or len(ids) != len(draft.actions):
        raise OutputValidationError('every action must have a distinct local action_id such as A1')
    if not ids and any(step.action_ids for step in [*draft.sequence, *draft.decision_gaps]):
        raise OutputValidationError('actions is empty but sequence or gaps reference absent decisions. Supply the '
                                    'actual sourced actions and their local IDs, then link the sequence to them.')
    problems = list(chair_content_problems(draft))
    for rule in (decision_content_problem, action_reason_problem):
        if issue := rule(ids, draft.no_action_reason):
            problems.append(issue)
    for field in ('sequence', 'decision_gaps'):
        for index, item in enumerate(getattr(draft, field)):
            if (field == 'sequence' and not item.action_ids or set(item.action_ids) - ids
                    or len(set(item.action_ids)) != len(item.action_ids)):
                problems.append(Problem((field, index, 'action_ids'), f'{field}/{index} links {item.action_ids}; '
                    f'use distinct existing action IDs from {sorted(ids)}. Each sequence step needs a linked action.', list[str]))
    if problems:
        raise LocalError(*problems)


def action_needs_limitation(action, evidence, clinical_as_of):
    if getattr(action, 'source_status', None) == 'unresolved':
        return True
    if missing_surgical_target(action) or undefined_regimen(action):
        return True
    if action.pharmacy_review_status in {'unreviewed', 'conditional', 'unsafe'}:
        return True
    if action.kind in TREATMENT and (not action.e_refs or not action.prerequisites):
        return True
    high_risk = action.kind in TREATMENT | {'supportive', 'urgent'}
    if any(not _parameter_has_numeric_support(parameter, evidence, require_unit=high_risk)
           for parameter in action.parameters):
        return True
    operational_text = [action.action, action.procedure, action.rationale, *action.prerequisites, *action.alternatives,
                        *action.pharmacy_conditions,
                        *action.risks,
                        *(condition for param in action.parameters for condition in param.conditions)]
    if any(contains_exec_parameter(text) for text in operational_text):
        return True
    cutoff = latest_date(clinical_as_of)
    if cutoff:
        refs = set(action.e_refs) | {ref for param in action.parameters for ref in param.e_refs}
        if any((published := latest_date(evidence[ref].publication_date)) and published > cutoff for ref in refs):
            return True
    return False


def restrict_actions(actions, evidence, clinical_as_of):
    return [action for action in actions if not action_needs_limitation(action, evidence, clinical_as_of)]


def source_matches(item, patient):
    statement = normalized_text(item.statement).strip()
    return bool(statement) and any(statement == normalized_text(patient[ref]).strip() for ref in item.p_refs)


def history_has_instruction(value, patient, refs=()):
    """Historical fields can quote a sourced order. Check the whole span, including negation."""
    if isinstance(value, dict):
        refs = value.get('p_refs', refs)
        return any(history_has_instruction(child, patient, refs) for key, child in value.items()
                   if key not in ('p_refs', 'e_refs'))
    if isinstance(value, list):
        return any(history_has_instruction(child, patient, refs) for child in value)
    return (isinstance(value, str) and has_unstructured_instruction(value)
            and not any(normalized_text(value).strip() == normalized_text(patient[ref]).strip() for ref in refs))


def observations_have_instruction(findings, patient):
    return any(history_has_instruction(item.model_dump(), patient) for item in findings)


def source_observations(findings, patient):
    observations = []
    for item in findings:
        if source_matches(item, patient):
            observations.append(item.model_copy(update={'observation_date': None, 'date_precision': 'unknown',
                                      'comparison_target': None, 'anatomical_compartment': None, 'certainty': 'reported'}))
    return observations


def publish_specialist(run, *, withheld, patient, corrected):
    opinion = run.opinion
    if opinion is not None:
        prose = opinion.model_dump(exclude={'proposed_actions', 'patient_findings', 'specialty_details'})
        historical = {'actual_medications', 'reconciled_medications', 'prior_irradiation', 'episodes', 'lesions', 'results'}
        details = opinion.specialty_details
        withheld = (withheld or corrected or has_unstructured_instruction(prose)
                    or has_unstructured_instruction(details.model_dump(exclude=historical))
                    or history_has_instruction(details.model_dump(include=historical), patient)
                    or observations_have_instruction(opinion.patient_findings, patient))
        if withheld:
            opinion = opinion.model_copy(update={
                'assessment': [], 'evidence_uses': [], 'proposed_actions': [],
                'patient_findings': source_observations(opinion.patient_findings, patient),
                'specialty_details': type(opinion.specialty_details)(),
                'decision_gaps': [],
                'limitations': [
                    '主席已处置该科部分原始意见。该科完整意见及处置记录见授权研究稿。' if corrected
                    else '专科解释和行动须独立核查。病历原文见来源附录。'],
            })
        else:
            # Exact radiation parameters belong to the audited Chair actions.
            specialty = opinion.specialty_details
            if isinstance(specialty, RadiationDetails):
                plans = [plan.model_copy(update={'total_dose': None, 'dose_per_fraction': None, 'fractions': None})
                         for plan in specialty.plans
                         if not any(contains_exec_parameter(text) for text in (plan.technique, plan.target))]
                specialty = specialty.model_copy(update={'plans': plans})
            limits = list(opinion.limitations)
            if opinion.proposed_actions and not (opinion.assessment or opinion.patient_findings or opinion.evidence_uses
                                                 or opinion.decision_gaps or limits):
                limits.append('本科候选行动见授权研究稿，主席采纳的行动见 MDT 综合决策。')
            opinion = opinion.model_copy(update={'specialty_details': specialty, 'proposed_actions': [], 'limitations': limits})
    return SpecialistSection(record=SpecialistStatus(role=run.record.role, execution_status=run.record.execution_status), opinion=opinion)
