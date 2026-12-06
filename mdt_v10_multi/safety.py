from __future__ import annotations

import re
import unicodedata

from pydantic import ValidationError

from mdt_v10.dates import latest_date
from mdt_v10.llm import OutputValidationError

from .content import chair_content_problems
from .models import (
    ChairReadiness, ClinicalRoles, EvidenceParameter, RadiationDetails, ReadinessBlocker, SpecialistSection, SpecialistStatus,
)
from .pharmacy import missing_procedure_target, needs_pharmacy_review, undefined_regimen
from .validation import LocalError, Problem, action_reason_problem, decision_content_problem, is_verbatim_patient_statement


TREATMENT = {'systemic', 'surgery', 'radiation', 'perioperative'}
NUMBER = r'[+\-−]?[0-9]+(?:\.[0-9]+)?'
RANGE_SEPARATOR = r'(?:\s*[-–—~～至]\s*|\s+to\s+)'
QUANTITY = re.compile(rf'([<>≤≥≈]=?)?\s*({NUMBER})(?:{RANGE_SEPARATOR}({NUMBER}))?')
COMPARATORS = {
    '<': r'<(?![=])|\bless than\b|\bbelow\b|(?<!不)小于|(?<!不)低于',
    '<=': r'<=|≤|\bless than or equal to\b|\bat most\b|\bup to\b|不超过|不大于',
    '>': r'>(?![=])|\bgreater than\b|\babove\b|(?<!不)大于|高于',
    '>=': r'>=|≥|\bgreater than or equal to\b|\bat least\b|不少于|不低于|不小于',
    '≈': r'≈|\bapproximately\b|\babout\b|约',
}
BOUND_PREFIX = re.compile(r'(?:' + '|'.join(COMPARATORS.values()) + r'|[=+\-−])\s*$')
UNIT_ALIASES = (
    ('month', 'months', '月', '个月'), ('week', 'weeks', '周'), ('day', 'days', '天', '日'),
    ('hour', 'hours', '小时'), ('gy', '戈瑞'), ('cgy', '厘戈瑞'), ('fraction', 'fractions', '次', '分次'),
    ('mg', '毫克'), ('mcg', 'μg', 'ug', '微克'), ('g', '克'), ('ml', '毫升'), ('mm', '毫米'), ('cm', '厘米'),
)
EXEC_PARAMETER = re.compile(
    r'\d+(?:\.\d+)?\s*(?:mg|mcg|[μµu]g|g(?!\s*/\s*l(?![a-z]))|mL|Gy|cGy|IU|U|fractions?|毫克|微克|克|毫升|戈瑞|次/日|次/天|分次)'
    r'(?![A-Za-z])|(?:停药|暂停|恢复|hold)\s*(?:前|后|for\s*)?\s*\d+\s*(?:天|小时|周|hours?|days?|weeks?)'
    r'|\d+\s*(?:天|小时|周)\s*(?:前|后)\s*(?:暂停|停药|恢复)', re.IGNORECASE,
)
DIRECTIVE = re.compile(r'^\s*(?:please\s+)?(?:repeat|recheck)\b|'
                       r'\b(?:administer|apply|prescribe|give|start|hold|resume|take|deliver|execute)\b|'
                       r'应予|建议|给予|予以|口服|静滴|注射|开立|开始|维持|暂停|恢复|实施|安排|照射|给药')
HISTORICAL_ADMINISTRATION = re.compile(r'((?:既往|曾(?:经)?)(?:持续|长期|规律|间断|\s)*)(?:口服|静滴|注射)')
DECISION_QUANTITY = re.compile(
    rf'(?:[<>≤≥≈]=?\s*{NUMBER}|(?<![a-z0-9.]){NUMBER}(?:{RANGE_SEPARATOR}{NUMBER})?\s*'
    r'(?:mg|mcg|[μu]g|g(?!\s*/\s*l(?![a-z]))|ml|gy|cgy|iu|mm|cm|%|fractions?|'
    r'months?|weeks?|days?|hours?|毫克|微克|克|毫升|戈瑞|毫米|厘米|分次|次(?!要|数)|周|天|小时|个月))(?![a-z\d])'
)
HISTORICAL_QUANTITY = re.compile(
    r'既往|曾|病历|原文|已记录|已照射|旧计划|影像显示|测得|现测|目前|现有|由.*(?:至|增|缩)|'
    r'\b(?:historical|documented|prior|measured|reported|current)\b')
THRESHOLD_OR_PLAN = re.compile(
    r'阈值|安全间距|达到|低于|高于|不少于|不超过|间隔|疗程|分次|分割|必要时|若|一旦|'
    r'\b(?:threshold|cutoff|clearance|limit|within|at least|if|every|after|above|below)\b')
CLINICAL_CLAUSE = re.compile(r'[。；;，,\n]|(?<!\d)\.|\.(?!\d)')
ACTION_PROSE = ('action', 'procedure', 'rationale', 'prerequisites', 'alternatives', 'pharmacy_conditions', 'risks')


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


def draft_instruction_locations(draft, patient):
    prose = draft.model_dump(include={'specialist_differences', 'specialist_dispositions', 'decision_gaps',
                                      'uncertainties'})
    locations = {(field, index) for field, rows in prose.items() for index, row in enumerate(rows)
                 if has_unstructured_instruction(row)}
    for index, row in enumerate(draft.current_status):
        sourced = source_matches(row, patient)
        # A verbatim record can use an administration verb as part of the documented history.
        statement = HISTORICAL_ADMINISTRATION.sub(r'\1用药', row.statement) if sourced else row.statement
        if (has_unstructured_instruction(statement)
                or _operational_quantity(statement, _patient_text(row.p_refs, patient), contextual_fact=sourced)):
            locations.add(('current_status', index))
    locations.update(('timeline', index) for index, row in enumerate(draft.timeline)
                     if history_has_instruction(row.model_dump(), patient)
                     or (not source_matches(row, patient)
                         and _operational_quantity(row.statement, _patient_text(row.p_refs, patient))))
    locations.update(('sequence', index) for index, step in enumerate(draft.sequence)
                     if any(sequence_quantity_problems(step, ('sequence', index), patient)))
    locations.update(('decision_gaps', index) for index, gap in enumerate(draft.decision_gaps)
                     if any(_operational_quantity(value, ()) for value in gap.model_dump(exclude={'action_ids'}).values()))
    locations.update(('uncertainties', index) for index, item in enumerate(draft.uncertainties)
                     if _operational_quantity(item, ()))
    if _operational_quantity(draft.no_action_reason, ()):
        locations.add(('no_action_reason', None))
    return locations


def retain_linked_actions(draft, actions):
    """Retain complete coordination groups when some of their actions are withheld."""
    links = [set(step.action_ids) for step in [*draft.sequence, *draft.decision_gaps]]
    original = {action.action_id: action for action in draft.actions}
    withheld = original.keys() - {action.action_id for action in actions}
    while withheld:
        labels = _withheld_action_labels(original[key] for key in withheld)
        affected = set().union(*(group for group in links if group & withheld))
        affected.update(action.action_id for action in actions if action.action_id not in withheld
                        and _repeats_withheld_action((getattr(action, field) for field in ACTION_PROSE), labels))
        if affected <= withheld:
            break
        withheld.update(affected)
    return [action for action in actions if action.action_id not in withheld]


def _withheld_action_labels(actions):
    return {normalized_text(action.action).strip().rstrip('.。') for action in actions} - {''}


def _repeats_withheld_action(values, labels):
    return any(label in normalized_text(text) for value in values
               for text in (value if isinstance(value, list) else (value,)) if isinstance(text, str)
               for label in labels)


def retain_linked_prose(rows, withheld_actions):
    labels = _withheld_action_labels(withheld_actions)
    # A surviving ID does not make an explicit repetition of a withheld action publishable.
    return [row for row in rows if row.action_ids and not _repeats_withheld_action(row.model_dump().values(), labels)]


def _parameter_has_numeric_support(parameter, evidence, *, require_unit):
    match = QUANTITY.fullmatch(normalized_text(parameter.value).strip())
    if not match:
        return False
    unit = normalized_text(parameter.unit).strip()
    if not unit and require_unit:
        return False
    aliases = next((aliases for aliases in UNIT_ALIASES if unit in aliases), (unit,))
    marker = '|'.join(re.escape(alias).replace(r'\ ', r'\s*') for alias in aliases)
    comparator, low, high = match.groups()
    comparator = {'≤': '<=', '≥': '>='}.get(comparator, comparator)
    prefix = COMPARATORS.get(comparator, re.escape(comparator or ''))
    quantity = (rf'(?:{prefix})\s*' if prefix else '') + re.escape(low)
    if high:
        quantity += RANGE_SEPARATOR + re.escape(high)
    # A slash before a number can separate a total dose from its fraction count.
    unit_pattern = rf'\s*(?:{marker})(?![a-z0-9%]|\s*(?:/(?!\s*\d)|每))' if unit else ''
    pair = re.compile(rf'(?<![\d.a-z+\-−]){quantity}(?![\d.]){unit_pattern}')
    for ref in parameter.e_refs:
        if ref not in evidence:
            continue
        item = evidence[ref]
        excerpt = normalized_text(item['excerpt'] if isinstance(item, dict) else item.excerpt)
        for occurrence in pair.finditer(excerpt):
            before = excerpt[:occurrence.start()]
            if BOUND_PREFIX.search(before) or re.search(rf'\d\s*(?:{marker})?{RANGE_SEPARATOR}$', before):
                continue
            if re.match(rf'{RANGE_SEPARATOR}{NUMBER}', excerpt[occurrence.end():]):
                continue
            return True
    return False


def _patient_text(refs, patient):
    return [normalized_text(patient[ref]) for ref in (refs if isinstance(refs, list) else [])
            if isinstance(ref, str) and ref in patient]


def _operational_quantity(text, cited_patient, *, contextual_fact=False):
    for clause in CLINICAL_CLAUSE.split(normalized_text(text)):
        numbers = list(DECISION_QUANTITY.finditer(clause))
        if not numbers and not contains_exec_parameter(clause):
            continue
        if (numbers and (contextual_fact or HISTORICAL_QUANTITY.search(clause))
                and not (DIRECTIVE.search(clause) or THRESHOLD_OR_PLAN.search(clause))
                and all(any(re.search(rf'(?<![\d.]){re.escape(number.group())}(?![\da-z])', span)
                            for span in cited_patient) for number in numbers)):
            continue
        return True
    return False


def action_quantity_problems(row, path, evidence, patient):
    """Check intake using the same sources visible to the proposal. Meaning is independently reviewed."""
    refs = list(patient) if row.get('source_status') == 'unresolved' else row.get('p_refs')
    patient_text = _patient_text(refs, patient)
    for field in ACTION_PROSE:
        value = row.get(field)
        if field == 'procedure' and isinstance(value, dict):
            value = value.get('name')
        texts = value if isinstance(value, list) else [value]
        if any(isinstance(item, str) and _operational_quantity(item, patient_text, contextual_fact=field == 'rationale')
               for item in texts):
            yield Problem((*path, field), 'Remove prospective intervals, thresholds, doses or other executable numbers '
                          'from this prose field, including numbers in cited recommendations. Keep the clinical reason '
                          'and qualitative conditions. Use a structured quantity only with direct E support.',
                          isolate=path, category='operational_quantity')
    if not isinstance(row.get('parameters'), list):
        return
    for raw in row['parameters']:
        try:
            parameter = EvidenceParameter.model_validate(raw)
        except ValidationError:
            continue  # Type and source-reference errors are collected by the wire validator.
        if (not _parameter_has_numeric_support(parameter, evidence, require_unit=True)
                or any(_operational_quantity(text, ()) for text in [parameter.name, *parameter.conditions])):
            yield Problem((*path, 'parameters'), 'Use only a decision-relevant numeric value or range with its unit '
                          'explicitly in a cited E passage. Keep qualitative conditions in prerequisites. Remove '
                          'unsupported quantities from the entire action and keep the source or safety gap visible.',
                          list[EvidenceParameter], path, category='quantity_source')
            break


def radiation_plan_quantity_problems(row, path, evidence):
    for field in ('total_dose', 'dose_per_fraction', 'fractions'):
        if row.get(field) is None:
            continue
        try:
            parameter = EvidenceParameter.model_validate(row[field])
        except ValidationError:
            continue
        if (not _parameter_has_numeric_support(parameter, evidence, require_unit=True)
                or any(_operational_quantity(text, ()) for text in [parameter.name, *parameter.conditions])):
            yield Problem((*path, field), 'Supply a directly supported quantity and qualitative conditions, or use null.',
                          EvidenceParameter | None, path, category='quantity_source')


def sequence_quantity_problems(step, path, patient):
    refs = list(patient) if step.source_status == 'unresolved' else step.p_refs
    if _operational_quantity(step.statement, _patient_text(refs, patient)):
        yield Problem((*path, 'statement'), 'Describe clinical sequencing and qualitative triggers. Keep unverified '
                      'dose, intervals and thresholds out of the coordination text.', category='operational_quantity')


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


def validate_draft_structure(draft, *, patient_text=None):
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
    for field in ('sequence', 'decision_gaps'):
        for index, item in enumerate(getattr(draft, field)):
            if (field == 'sequence' and not item.action_ids or set(item.action_ids) - ids
                    or len(set(item.action_ids)) != len(item.action_ids)):
                problems.append(Problem((field, index, 'action_ids'), f'{field}/{index} links {item.action_ids}; '
                    f'use distinct existing action IDs from {sorted(ids)}. Each sequence step needs a linked action.', list[str]))
    if problems:
        raise LocalError(*problems)


def action_needs_limitation(action, evidence, clinical_as_of, patient=None):
    if getattr(action, 'source_status', None) == 'unresolved':
        return True
    if missing_procedure_target(action) or undefined_regimen(action):
        return True
    if action.pharmacy_review_status == 'not_applicable' and needs_pharmacy_review(action):
        return True
    if action.pharmacy_review_status in {'unreviewed', 'conditional', 'unsafe'}:
        return True
    if action.kind in TREATMENT and (not action.e_refs or not action.prerequisites):
        return True
    high_risk = action.kind in TREATMENT | {'supportive', 'urgent'}
    if any(not _parameter_has_numeric_support(parameter, evidence, require_unit=high_risk)
           for parameter in action.parameters):
        return True
    if patient is None:
        # Standalone and historical callers without a P snapshot still check execution directives.
        if any(contains_exec_parameter(text) for field in ACTION_PROSE
               for text in ([getattr(action, field)] if field in ('action', 'procedure', 'rationale')
                            else getattr(action, field))):
            return True
    elif any(action_quantity_problems(action.model_dump(), (), evidence, patient)):
        return True
    if any(_operational_quantity(text, ()) for param in action.parameters for text in [param.name, *param.conditions]):
        return True
    cutoff = latest_date(clinical_as_of)
    if cutoff:
        refs = set(action.e_refs) | {ref for param in action.parameters for ref in param.e_refs}
        if any(ref not in evidence or ((published := latest_date(evidence[ref].publication_date)) and published > cutoff)
               for ref in refs):
            return True
    return False


def restrict_actions(actions, evidence, clinical_as_of, patient=None):
    return [action for action in actions if not action_needs_limitation(action, evidence, clinical_as_of, patient)]


def source_matches(item, patient):
    if is_verbatim_patient_statement(item.model_dump(include={'statement', 'p_refs'}), patient):
        return True
    statement = normalized_text(item.statement).strip()
    return bool(statement) and any(ref in patient and statement == normalized_text(patient[ref]).strip() for ref in item.p_refs)


def history_has_instruction(value, patient, refs=()):
    """Historical fields can quote a sourced order. Check the whole span, including negation."""
    if isinstance(value, dict):
        refs = value.get('p_refs', refs)
        verbatim = is_verbatim_patient_statement(value, patient)
        return any(history_has_instruction(child, patient, refs) for key, child in value.items()
                   if key not in ('p_refs', 'e_refs') and not (key == 'statement' and verbatim))
    if isinstance(value, list):
        return any(history_has_instruction(child, patient, refs) for child in value)
    return (isinstance(value, str) and has_unstructured_instruction(value)
            and not any(ref in patient and normalized_text(value).strip() == normalized_text(patient[ref]).strip() for ref in refs))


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
