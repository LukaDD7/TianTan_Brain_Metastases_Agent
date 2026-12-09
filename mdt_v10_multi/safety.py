from __future__ import annotations

import re
import unicodedata

from pydantic import ValidationError

from mdt_v10.llm import OutputValidationError

from .content import chair_content_problems
from .models import ChairReadiness, ClinicalRoles, EvidenceParameter, ReadinessBlocker
from .validation import LocalError, Problem, action_reason_problem, decision_content_problem


NUMBER = r'[+\-−]?[0-9]+(?:\.[0-9]+)?'
THOUSANDS = re.compile(r'(?<![0-9.,])[1-9][0-9]{0,2}(?:,[0-9]{3})+(?![0-9]|,[0-9])')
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
REASSESSMENT = re.compile(r'\b(?:repeat|recheck)\b|\bfollow up\b|\bfollow-up (?:in|within)\b|'
                          r'\bnext (?:mri?|ct|scan|visit) (?:in|within)\b|\bcurrent plan\s*:|'
                          r'\bfollow-up\b[^。；;\n]*\bis (?:planned|scheduled)\b|'
                          r'\bplan(?: for)?\s+(?:a\s+)?follow[- ]up\b|'
                          r'(?:安排|拟|计划|建议)[^。；;\n]*(?:复查|复诊|随访)')
DIRECTIVE = re.compile(REASSESSMENT.pattern + r'|'
                       r'\b(?:administer|apply|prescribe|give|start|hold|resume|continue|take|deliver|execute|recommend(?:s|ed)?)\b|'
                       r'\b(?:may|can|could|should) be (?:continued|resumed|started|administered|prescribed|obtained|performed)\b|'
                       r'应予|建议|给予|予以|口服|静滴|注射|开立|开始|维持|暂停|恢复|实施|安排|照射|给药|'
                       r'(?:可以|可|应|需|宜)\s*(?:继续|重启|使用)')
DECISION_QUANTITY = re.compile(
    rf'(?:[<>≤≥≈]=?\s*{NUMBER}|(?<![a-z0-9.]){NUMBER}(?:{RANGE_SEPARATOR}{NUMBER})?\s*'
    r'(?:mg|mcg|[μu]g|g(?!\s*/\s*l(?![a-z]))|ml|gy|cgy|iu|mm|cm|%|fractions?|'
    r'months?|weeks?|days?|hours?|cycles?|毫克|微克|克|毫升|戈瑞|毫米|厘米|分次|次(?!要|数)|周期|周|天|小时|个月))(?![a-z\d])'
)
HISTORICAL_QUANTITY = re.compile(
    r'既往|曾|病历|原文|已记录|已照射|旧计划|影像显示|测得|现测|目前|现有|由.*(?:至|增|缩)|'
    r'\b(?:historical|documented|prior|measured|reported|current)\b')
THRESHOLD_OR_PLAN = re.compile(
    r'阈值|安全间距|达到|低于|高于|不少于|不超过|间隔|疗程|分次|分割|必要时|若|一旦|'
    r'\b(?:threshold|cutoff|clearance|limit|within|at least|if|every|after|above|below)\b')
CLINICAL_SENTENCE = re.compile(r'[。；;\n]|(?<!\d)\.|\.(?!\d)')
CLINICAL_CLAUSE = re.compile(CLINICAL_SENTENCE.pattern + r'|[，,]')
ACTION_PROSE = ('action', 'procedure', 'rationale', 'prerequisites', 'alternatives', 'pharmacy_conditions', 'risks')
def normalized_text(value):
    return unicodedata.normalize('NFKC', value or '').casefold()


def contains_exec_parameter(value):
    return bool(EXEC_PARAMETER.search(normalized_text(value)))


def _parameter_has_numeric_support(parameter, evidence, *, require_unit):
    def normalize_quantity(value):
        # Preserve narrow digit grouping before NFKC folds these spaces into ASCII spaces.
        value = re.sub(r'(?<=\d)[\u00a0\u2009\u202f](?=\d)', ',', value)
        return THOUSANDS.sub(lambda match: match[0].replace(',', ''), normalized_text(value))

    match = QUANTITY.fullmatch(normalize_quantity(parameter.value).strip())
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
        quantity += (rf'(?:\s*(?:{marker}))?' if unit else '') + RANGE_SEPARATOR + re.escape(high)
    denominator = '/'
    if unit in {'gy', '戈瑞', 'cgy', '厘戈瑞'}:
        # A dose followed by a fraction count is distinct from a concentration or rate.
        denominator = rf'/(?!\s*{NUMBER}\s*(?:fractions?\b|fx\b|分次|次))'
    unit_pattern = rf'\s*(?:{marker})(?![a-z0-9%]|\s*(?:{denominator}|每|\bper\b|[·⋅]\s*[a-zμ]))' if unit else ''
    pair = re.compile(rf'(?<![\d.a-z+\-−])(?<!\d,){quantity}(?!\d|[.,]\d){unit_pattern}')
    for ref in parameter.e_refs:
        if ref not in evidence:
            continue
        item = evidence[ref]
        excerpt = normalize_quantity(item['excerpt'] if isinstance(item, dict) else item.excerpt)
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
            yield Problem((*path, field), 'Rewrite this field in its original JSON type. Express the clinical reason '
                          'and conditions without executable quantities. Refer to the documented observation or '
                          'applicable evidence in words if a number is unnecessary in this field.',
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
            yield Problem((*path, 'parameters'), 'Return the complete list of parameters supported by the cited '
                          'E passages, preserving their values or ranges and units. Use an empty list when none are '
                          'needed or supported.',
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
