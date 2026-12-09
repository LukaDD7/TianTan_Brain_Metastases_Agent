from __future__ import annotations

import json
import re
import unicodedata

from pydantic import ValidationError

from mdt_v10.dates import latest_date
from mdt_v10.llm import OutputValidationError

from .chair_assembly import disputed_observation, observation_signature
from .content import chair_content_problems
from .decision import specialist_object
from .evidence import FORMULATION_ALIASES, LABEL_ALIASES, label_identity
from .models import (
    ChairReadiness, ClinicalRoles, EvidenceParameter, PatientFinding, RadiationDetails, ReadinessBlocker, SpecialistSection,
    SpecialistStatus,
)
from .pharmacy import NEW_EXPOSURE, explicit_procedure_scope, missing_procedure_target, needs_pharmacy_review, undefined_regimen
from .validation import LocalError, Problem, action_reason_problem, decision_content_problem, is_verbatim_patient_statement


TREATMENT = {'systemic', 'surgery', 'radiation', 'perioperative'}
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
NON_EXPOSURE = re.compile(
    r'^(?:(?:避免|暂缓|不宜|不建议|不要|勿)(?:按照旧记录)?\s*(?:启用|开始|恢复|重启|使用|给药)\s*'
    r'|(?:avoid|defer)\s+(?:restarting|resuming|starting|using|administering)\s+'
    r'|do not\s+(?:restart|resume|start|use|administer)\s+)'
)
DOCUMENTED_FORM_ALIAS = re.compile(r'([\u3400-\u9fff]{4,})\s*\(([^(),]+),\s*([^(),]+)(?=[,)])')
DIRECT_ORDER = re.compile(r'^(?:(?:please\s+)?(?:(?:administer|prescribe|give|hold|resume|take)\b|'
                          r'start\s+(?!date\b)|schedule\s+(?!(?:is|was|of)\b))|'
                          r'(?:(?:建议|请|应予)?立即|请)(?:给予|开始|口服|静滴|注射|开立|照射|给药|暂停|停用|停药|恢复))')
HISTORICAL_ADMINISTRATION = re.compile(r'((?:既往|曾(?:经)?)(?:持续|长期|规律|间断|\s)*)(?:口服|静滴|注射)')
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
IMAGING_MODALITY = re.compile(r'\b(?:mri?|ct)\b|磁共振', re.ASCII)


def normalized_text(value):
    return unicodedata.normalize('NFKC', value or '').casefold()


def contains_exec_parameter(value):
    return bool(EXEC_PARAMETER.search(normalized_text(value)))


def _has_direct_order(prose):
    return any(DIRECT_ORDER.match(part.lstrip()) for part in CLINICAL_CLAUSE.split(prose))


def _contrast_instructions(prose, labels=()):
    return (clause for sentence in CLINICAL_SENTENCE.split(prose)
            if DIRECTIVE.search(sentence) or NEW_EXPOSURE.search(sentence) or any(label in sentence for label in labels)
            for clause in re.split(r'[，,]', sentence) if explicit_procedure_scope(clause))


def has_unstructured_instruction(value):
    if isinstance(value, str):
        prose = normalized_text(value)
        return (_has_direct_order(prose) or any(_contrast_instructions(prose))
                or any(DIRECTIVE.search(part) and (contains_exec_parameter(part)
                       or (REASSESSMENT.search(part) and DECISION_QUANTITY.search(part)))
                       for part in re.split(r'[。；;\n]', prose)))
    if isinstance(value, dict):
        return any(map(has_unstructured_instruction, value.values()))
    if isinstance(value, list):
        return any(map(has_unstructured_instruction, value))
    return False


def draft_instruction_locations(draft, patient, evidence):
    """Locate misplaced instructions and numeric conditions that affect linked actions."""
    prose = draft.model_dump(include={'specialist_differences', 'specialist_dispositions', 'decision_gaps',
                                      'uncertainties'})
    locations = {(field, index) for field, rows in prose.items() for index, row in enumerate(rows)
                 if has_unstructured_instruction(row)}
    for index, row in enumerate(draft.current_status):
        sourced = source_matches(row, patient)
        # A verbatim record can use an administration verb as part of the documented history.
        statement = HISTORICAL_ADMINISTRATION.sub(r'\1用药', row.statement) if sourced else row.statement
        normalized = normalized_text(statement).strip()
        evidence_quote = (bool(row.e_refs) and not (DIRECTIVE.search(normalized) or THRESHOLD_OR_PLAN.search(normalized))
                          and any(ref in evidence and normalized in normalized_text(evidence[ref].excerpt)
                                  for ref in row.e_refs))
        if (has_unstructured_instruction(statement)
                or (not evidence_quote and _operational_quantity(
                    statement, _patient_text(row.p_refs, patient), contextual_fact=sourced))):
            locations.add(('current_status', index))
    locations.update(('timeline', index) for index, row in enumerate(draft.timeline)
                     if history_has_instruction(row.model_dump(), patient)
                     or (not source_matches(row, patient)
                         and _operational_quantity(row.statement, _patient_text(row.p_refs, patient))))
    locations.update(('sequence', index) for index, step in enumerate(draft.sequence)
                     if _has_direct_order(normalized_text(step.statement))
                     or any(_contrast_instructions(normalized_text(step.statement))))
    linked_conditions = {('sequence', index) for index, step in enumerate(draft.sequence)
                         if any(sequence_quantity_problems(step, ('sequence', index), patient))}
    linked_conditions.update(
        ('decision_gaps', index) for index, gap in enumerate(draft.decision_gaps)
        if any(_operational_quantity(value, ()) for value in gap.model_dump(exclude={'action_ids'}).values())
    )
    locations.update(('uncertainties', index) for index, item in enumerate(draft.uncertainties)
                     if _operational_quantity(item, ()))
    if has_unstructured_instruction(draft.no_action_reason) or _operational_quantity(draft.no_action_reason, ()):
        locations.add(('no_action_reason', None))
    return locations | linked_conditions, linked_conditions


def retain_linked_actions(draft, actions, patient, *, chair_links=None, unsafe_prose=(), unsafe_conditions=(),
                          disputed_sequence=()):
    """Retain publishable actions and the decision gaps that qualify them."""
    original = {action.action_id: action for action in draft.actions}
    withheld = original.keys() - {action.action_id for action in actions}
    groups = {}
    dependencies = []
    semantic = chair_links is not None
    blocking_locations = set(unsafe_prose if semantic else unsafe_conditions)
    blocking_locations.update(('sequence', index) for index in disputed_sequence)
    for index, step in enumerate(draft.sequence):
        location = ('sequence', index)
        ids = step.action_ids
        if ids and semantic and location in chair_links:
            # Chair assembly stores the dependent first, followed by its prerequisites.
            dependencies.append((index, ids[0], set(ids[1:])))
            if location in blocking_locations:
                withheld.add(ids[0])
        else:
            groups[location] = set(ids)
    shared_gaps = {}
    for index, gap in enumerate(draft.decision_gaps):
        # The semantic Chair uses these links to identify the affected actions.
        # Only the sequence carries the prerequisites to those actions.
        if not semantic or ('decision_gaps', index) not in chair_links:
            groups['decision_gaps', index] = set(gap.action_ids)
        else:
            shared_gaps[index] = set(gap.action_ids)
    for location, linked in groups.items():
        if location in blocking_locations:
            withheld.update(linked)
    for index, linked in shared_gaps.items():
        if ('decision_gaps', index) in blocking_locations:
            withheld.update(linked)
    while withheld:
        withheld_rows = [original[key] for key in withheld]
        labels = _withheld_action_labels(withheld_rows)
        treatment_terms = _withheld_treatment_terms(withheld_rows, patient)
        contrast_modalities = _withheld_contrast_modalities(withheld_rows)
        affected = set()
        for (field, index), linked in groups.items():
            if linked & withheld or (semantic and linked and _repeats_withheld_action(
                    (getattr(draft, field)[index].model_dump(),),
                    labels, treatment_terms, contrast_modalities)):
                affected.update(linked)
        for index, dependent, prerequisites in dependencies:
            if dependent not in withheld and (prerequisites & withheld or _repeats_withheld_action(
                    (draft.sequence[index].statement,), labels, treatment_terms, contrast_modalities)):
                affected.add(dependent)
        for index, linked in shared_gaps.items():
            if linked - withheld and _repeats_withheld_action(
                    (draft.decision_gaps[index].model_dump(),),
                    labels, treatment_terms, contrast_modalities,
            ):
                affected.update(linked)
        for action in actions:
            if action.action_id in withheld:
                continue
            content = action.model_dump(include={*ACTION_PROSE, 'components', 'parameters'})
            # Only a standalone, typed instruction to avoid exposure can name
            # the withheld treatment here. Other mentions are kept for review.
            title = normalized_text(action.action).strip().rstrip('.。').strip()
            if (action.intent in {'avoid', 'defer'} and (match := NON_EXPOSURE.match(title))
                    and any(term.fullmatch(title[match.end():]) for term in treatment_terms)):
                content.pop('action')
            if _repeats_withheld_action(content.values(), labels, treatment_terms, contrast_modalities):
                affected.add(action.action_id)
        if affected <= withheld:
            break
        withheld.update(affected)
    gaps = []
    for index, gap in enumerate(draft.decision_gaps):
        if ('decision_gaps', index) in unsafe_prose:
            continue
        visible_ids = [action_id for action_id in gap.action_ids if action_id not in withheld]
        if len(visible_ids) == len(gap.action_ids):
            gaps.append(gap)
        elif visible_ids and index in shared_gaps:
            gaps.append(gap.model_copy(update={'action_ids': visible_ids}))
    return [action for action in actions if action.action_id not in withheld], gaps


def _withheld_action_labels(actions):
    return {normalized_text(action.action).strip().rstrip('.。') for action in actions} - {''}


def _withheld_treatment_terms(actions, patient):
    components = [component for action in actions for component in action.components]
    identities = {label_identity(component)[0] for component in components}
    names = identities | {normalized_text(component.name).strip() for component in components}
    names.update(alias for alias, name in LABEL_ALIASES.items() if name in identities)
    aliases = set()
    if names:
        for span in patient.values():
            for token, name, form in DOCUMENTED_FORM_ALIAS.findall(normalized_text(span)):
                formulation = FORMULATION_ALIASES.get(form.strip())
                if name.strip() not in names or not formulation:
                    continue
                suffix = max((term for term, mapped in FORMULATION_ALIASES.items()
                              if mapped == formulation and token.endswith(term)), key=len, default='')
                if suffix:
                    # Chinese prose may adjoin the drug name. A suffix match must
                    # contain a name as well as the documented dosage form.
                    min_length = max(4, len(suffix) + 1)
                    aliases.update(token[i:] for i in range(len(token) - min_length + 1))
    names.update(normalized_text(action.procedure).strip() for action in actions
                 if action.procedure and not explicit_procedure_scope(action.procedure))
    return [re.compile(r'(?<![a-z0-9])' + re.escape(name) + r'(?![a-z0-9])')
            for name in (names | aliases) - {''}]


def _imaging_modalities(value):
    return {'ct' if match == 'ct' else 'mr' for match in IMAGING_MODALITY.findall(normalized_text(value))}


def _withheld_contrast_modalities(actions):
    modalities = []
    for action in actions:
        for text in (action.procedure, action.action):
            if explicit_procedure_scope(text):
                modalities.append(_imaging_modalities(text))
                break
        else:
            if action.pharmacy_procedure == 'contrast':
                modalities.append(_imaging_modalities(action.procedure))
    # None means no contrast exposure was withheld. Empty means the withheld modality is unspecified.
    if not modalities:
        return None
    return set().union(*modalities) if all(modalities) else set()


def _repeats_withheld_action(values, labels, treatment_terms, contrast_modalities):
    for value in values:
        if isinstance(value, str):
            prose = normalized_text(value)
            # The same treatment can be recommended without an imperative. Keep
            # related prose in the research draft when its action is withheld.
            if (any(term.search(prose) for term in treatment_terms)
                    or any(label in prose and not explicit_procedure_scope(label) for label in labels)):
                return True
            if contrast_modalities is not None:
                for clause in _contrast_instructions(prose, labels):
                    mentioned = _imaging_modalities(clause)
                    if not contrast_modalities or not mentioned or contrast_modalities & mentioned:
                        return True
        if isinstance(value, dict):
            prose = (text for field, text in value.items() if field not in {'p_refs', 'e_refs', 'action_id', 'action_ids'})
            if _repeats_withheld_action(prose, labels, treatment_terms, contrast_modalities):
                return True
        if isinstance(value, list) and _repeats_withheld_action(value, labels, treatment_terms, contrast_modalities):
            return True
    return False


def retain_unrelated_prose(rows, withheld_actions, patient, *, history=False):
    labels = _withheld_action_labels(withheld_actions)
    terms = _withheld_treatment_terms(withheld_actions, patient)
    contrast_modalities = _withheld_contrast_modalities(withheld_actions)
    return [row for row in rows if not _repeats_withheld_action(
        (_without_verbatim_history(row if isinstance(row, str) else row.model_dump(), patient if history else None),),
        labels, terms, contrast_modalities)]


def _without_verbatim_history(raw, patient):
    if patient is None or not isinstance(raw, dict):
        return raw
    factual_fields = {'component', 'components'}
    if is_verbatim_patient_statement(raw, patient):
        factual_fields.add('statement')
    return {field: value for field, value in raw.items() if field not in factual_fields}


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
    if _has_direct_order(normalized_text(action.rationale)):
        return True
    # A proposal buried in prose must be covered by this action's explicit
    # operation before its pharmacy status can qualify the proposal.
    procedure_modalities = (_imaging_modalities(action.procedure)
                            if explicit_procedure_scope(action.procedure) else None)
    if any(procedure_modalities is None or not _imaging_modalities(clause) <= procedure_modalities
           for value in [action.rationale, *action.prerequisites, *action.alternatives,
                         *action.risks, *action.pharmacy_conditions]
           for clause in _contrast_instructions(normalized_text(value))):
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


def publish_specialist(run, *, allow_interpretations, patient, affected_targets, withheld_actions,
                       disputed_observations=()):
    opinion = run.opinion
    record = SpecialistStatus(role=run.record.role, execution_status=run.record.execution_status)
    if opinion is None:
        return SpecialistSection(record=record, opinion=None), False

    root = f'specialists/{record.role}'
    targets = {target for target in affected_targets if target == root or target.startswith(root + '/')}

    def assertion_key(item):
        statement = (observation_signature(item, type(item).model_fields.keys() - {'p_refs'})
                     if isinstance(item, PatientFinding)
                     else getattr(item, 'statement', None) or getattr(item, 'claim', None))
        if statement:
            return statement.strip(), frozenset(getattr(item, 'p_refs', ())), frozenset(getattr(item, 'e_refs', ()))

    # A disputed assertion may recur in another part of the same opinion.
    # Only propagate a whole-row restriction to an exact text and source match.
    held_assertions = {key for target in targets if (key := assertion_key(specialist_object(run, target)))}
    labels = _withheld_action_labels(withheld_actions)
    treatment_terms = _withheld_treatment_terms(withheld_actions, patient)
    contrast_modalities = _withheld_contrast_modalities(withheld_actions)
    historical = {'actual_medications', 'reconciled_medications', 'prior_irradiation', 'episodes', 'lesions', 'results'}
    isolated_history_sources = set()
    for item in run.record.isolated_items:
        section, field, *_ = item.location.split('/') + ['']
        if section != 'specialty_details' or field not in historical:
            continue
        original = json.loads(item.submitted_json)
        refs = original.get('p_refs') if isinstance(original, dict) else None
        if isinstance(refs, list):
            isolated_history_sources.update(ref for ref in refs if isinstance(ref, str) and ref in patient)
    held = False
    held_instruction = False

    def retain(path, row, *, history=False, children_checked=False):
        nonlocal held, held_instruction
        raw = row if isinstance(row, str) else row.model_dump()
        unsafe = history_has_instruction(raw, patient) if history else has_unstructured_instruction(raw)
        affected = any(path == target or path.startswith(target + '/')
                       or (not children_checked and target.startswith(path + '/'))
                       for target in targets)
        affected |= assertion_key(row) in held_assertions
        affected |= disputed_observation(row, disputed_observations)
        if path.startswith((f'{root}/assessment/', f'{root}/patient_findings/')):
            # Keep nonverbatim claims sharing a disputed history source in the research draft.
            affected |= (bool(isolated_history_sources.intersection(raw['p_refs']))
                         and not is_verbatim_patient_statement(raw, patient))
        held_instruction |= unsafe and not affected
        visible = not (unsafe or affected or _repeats_withheld_action(
            (_without_verbatim_history(raw, patient if history else None),), labels, treatment_terms, contrast_modalities))
        held |= not visible
        return visible

    findings = [row for index, row in enumerate(opinion.patient_findings)
                if retain(f'{root}/patient_findings/{index}', row, history=True)]
    details = opinion.specialty_details
    update = {}
    if not allow_interpretations:
        update = dict(assessment=[], evidence_uses=[], decision_gaps=[], specialty_details=type(details)(),
                      patient_findings=source_observations(findings, patient),
                      limitations=['专科解释和行动须独立核查。病历原文见来源附录。'])
    else:
        for field in ('assessment', 'evidence_uses', 'decision_gaps', 'limitations'):
            update[field] = [row for index, row in enumerate(getattr(opinion, field))
                             if retain(f'{root}/{field}/{index}', row)]
        specialty = {}
        for field in type(details).model_fields:
            path = f'{root}/specialty_details/{field}'
            value = getattr(details, field)
            if isinstance(value, list):
                retained = []
                for index, row in enumerate(value):
                    location = f'{path}/{index}'
                    if field == 'episodes':
                        responses = [response for j, response in enumerate(row.responses)
                                     if retain(f'{location}/responses/{j}', response, history=True)]
                        if len(responses) != len(row.responses):
                            row = row.model_copy(update={'responses': responses})
                            try:
                                row.require_episode_content()
                            except ValueError:
                                continue
                    if retain(location, row, history=field in historical, children_checked=field == 'episodes'):
                        retained.append(row)
                specialty[field] = retained
            elif value is not None:
                specialty[field] = value if retain(path, value) else None
        if isinstance(details, RadiationDetails):
            # Exact radiation parameters belong to the audited Chair actions.
            plans = specialty['plans']
            specialty['plans'] = [
                plan.model_copy(update={'total_dose': None, 'dose_per_fraction': None, 'fractions': None})
                for plan in plans
                if not any(contains_exec_parameter(value) for value in (plan.technique, plan.target))
            ]
            held_instruction |= len(specialty['plans']) != len(plans)
            held |= held_instruction
        if held or targets:
            update['limitations'].append('部分专科条目仍待复核。原始意见和相应审核见授权科研稿。')
        elif opinion.proposed_actions and not (findings or any(update.values()) or any(specialty.values())):
            update['limitations'].append('本科候选行动见授权科研稿，主席采纳的行动见 MDT 综合决策。')
        update.update(patient_findings=findings, specialty_details=details.model_copy(update=specialty))
    published = SpecialistSection(record=record, opinion=opinion.model_copy(update={**update, 'proposed_actions': []}))
    return published, held_instruction
