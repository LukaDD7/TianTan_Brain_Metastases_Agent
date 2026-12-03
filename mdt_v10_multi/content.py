from __future__ import annotations

import re
import unicodedata
from collections import Counter

from .validation import Problem


PLACEHOLDERS = {'n/a', 'na', 'none', 'null', 'unknown', 'tbd', 'todo', 'no action', 'no further action',
                'not applicable', '无', '暂无', '待定', '未知', '略', '同上', '无行动', '无需处理'}
SHORT_REVIEW = {'观察', '禁食', '停药', '转诊', '左侧'}
WORD = re.compile(r'[a-z0-9\u3400-\u9fff]', re.IGNORECASE)
ENGLISH_TOKEN = re.compile(r'[a-z]+(?:[-_][a-z]+)?', re.IGNORECASE)
TRAILING_FRAGMENT = re.compile(r'(?:[,，:：;；]|\b(?:and|or|with|because|for|to)|[的和与及在为将需并])$', re.IGNORECASE)


def _repetition(text):
    compact = re.sub(r'\s+', '', text)
    grams = [compact[i:i + 24] for i in range(max(0, len(compact) - 23))]
    repeated_grams = bool(grams) and 1 - len(set(grams)) / len(grams) >= 0.2
    sentences = [re.sub(r'\s+', '', row) for row in re.split(r'[。！？!?；;，,\n]+|(?<=[A-Za-z0-9\)])\.\s*', text)]
    counts = Counter(row for row in sentences if WORD.search(row))
    return repeated_grams or max(counts.values(), default=0) >= 2


def assess_content(value, *, review_short_chinese=True, review_single_english=True):
    if not isinstance(value, str):
        return 'degenerate', 'content must be a string'
    text = unicodedata.normalize('NFKC', value).strip()
    semantic = text.rstrip('。.!！?？').strip()
    compact = re.sub(r'\s+', '', semantic)
    if not compact or not WORD.search(compact):
        return 'degenerate', 'content is blank or contains only punctuation'
    if not re.search(r'[a-z\u3400-\u9fff]', compact, re.IGNORECASE):
        return 'degenerate', 'a number or symbol alone does not complete this narrative field'
    normalized = re.sub(r'\s+', ' ', semantic).casefold()
    wrapped_placeholder = re.fullmatch(
        r'(?:n/?a|none|null|unknown|tbd|todo)\s*(?:[（(](?:待补|待定|待完善|to be (?:determined|completed))[）)])?',
        normalized)
    chinese_placeholder = re.fullmatch(
        r'(?:具体|相关|实际|根本)?(?:原因|理由|信息|内容|情况|方案)?(?:目前|当前|尚|仍)?(?:待定|待补|待完善|未知|暂无|无)',
        normalized)
    labeled_placeholder = re.fullmatch(
        r'(?:(?:具体|相关|实际|根本)?(?:原因|理由|信息|内容|情况|方案)|reason|rationale|n/?a|none|null|unknown|tbd|todo)'
        r'\s*(?::|：|-)\s*(?:待定|待补|待完善|未知|暂无|无|n/?a|none|null|unknown|tbd|todo|to be (?:determined|completed))',
        normalized)
    if normalized in PLACEHOLDERS or wrapped_placeholder or chinese_placeholder or labeled_placeholder:
        return 'degenerate', 'placeholder does not complete the field semantics'
    if _repetition(text):
        return 'degenerate', 'content contains a repetition loop'
    if TRAILING_FRAGMENT.search(semantic):
        return 'degenerate', 'content ends as an incomplete fragment'
    if len(compact) == 1 and re.fullmatch(r'[\u3400-\u9fff]', compact):
        return 'degenerate', 'one isolated Chinese character does not express a comprehensible decision'
    if review_short_chinese and compact in SHORT_REVIEW:
        return 'needs_review', 'a plausible short clinical expression still needs its target, condition or rationale reviewed'
    if review_single_english and ENGLISH_TOKEN.fullmatch(semantic):
        return 'needs_review', 'one English token needs its intended clinical action or rationale reviewed'
    if review_short_chinese and re.search(r'[\u3400-\u9fff]', compact) and len(compact) <= 4:
        return 'needs_review', 'very short Chinese content needs semantic review rather than automatic acceptance'
    return 'adequate', None


def content_problem(path, value, *, isolate=None, review_short_chinese=True, review_single_english=True):
    status, reason = assess_content(value, review_short_chinese=review_short_chinese,
                                    review_single_english=review_single_english)
    if status == 'adequate':
        return None
    label = 'DEGENERATE' if status == 'degenerate' else 'NEEDS_REVIEW'
    return Problem(path, f'{label}: {reason}; supply a complete task-specific statement.', str, isolate,
                   category=f'content_{status}')


def chair_content_problems(value):
    if hasattr(value, 'model_dump'):
        value = value.model_dump(mode='json')
    if not isinstance(value, dict):
        return []
    problems = []
    for section, fields, isolatable in (
        ('current_status', ('statement',), False),
        ('timeline', ('statement',), True),
        ('actions', ('action', 'rationale'), True),
        ('sequence', ('statement',), True),
        ('specialist_differences', ('statement',), True),
        ('specialist_dispositions', ('statement',), True),
        ('decision_gaps', ('missing_information', 'why_it_matters', 'how_to_obtain', 'decision_branch'), True),
    ):
        rows = value.get(section, [])
        if not isinstance(rows, list):
            continue
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            if 'source_ref' in row and 'statement' not in row:
                continue
            location = (section, index) if isolatable else None
            for field in fields:
                problem = content_problem((section, index, field), row.get(field), isolate=location,
                                          review_short_chinese=section not in {'current_status', 'timeline'})
                if problem is not None:
                    problems.append(problem)
            if section == 'decision_gaps':
                problem = content_problem((section, index, 'responsible_specialty'),
                                          row.get('responsible_specialty'), isolate=location,
                                          review_short_chinese=False, review_single_english=False)
                if problem is not None:
                    problems.append(problem)
            if section == 'actions':
                for field in ('prerequisites', 'risks', 'alternatives', 'pharmacy_conditions'):
                    items = row.get(field) or []
                    if not isinstance(items, list):
                        continue
                    for offset, item in enumerate(items):
                        problem = content_problem((section, index, field, offset), item, isolate=location)
                        if problem is not None:
                            problems.append(problem)
                parameters = row.get('parameters') or []
                if not isinstance(parameters, list):
                    continue
                for offset, parameter in enumerate(parameters):
                    if not isinstance(parameter, dict) or not isinstance(parameter.get('conditions'), list):
                        continue
                    for condition_index, item in enumerate(parameter['conditions']):
                        problem = content_problem((section, index, 'parameters', offset, 'conditions', condition_index),
                                                  item, isolate=location)
                        if problem is not None:
                            problems.append(problem)
    uncertainties = value.get('uncertainties') or []
    if isinstance(uncertainties, list):
        for index, item in enumerate(uncertainties):
            problem = content_problem(('uncertainties', index), item, isolate=('uncertainties', index))
            if problem is not None:
                problems.append(problem)
    if value.get('no_action_reason') is not None:
        problem = content_problem(('no_action_reason',), value['no_action_reason'])
        if problem is not None:
            problems.append(problem)
    return problems


def specialist_content_problems(value, role):
    if hasattr(value, 'model_dump'):
        value = value.model_dump(mode='json')
    if not isinstance(value, dict) or value.get('applicability') == 'not_applicable':
        return []
    problems = []

    def check(path, text, parent):
        problem = content_problem(path, text, isolate=parent)
        if problem is not None:
            problems.append(problem)

    def check_action(section, index, row):
        parent = (section, index)
        for field in ('action', 'rationale'):
            check((*parent, field), row.get(field), parent)
        for field in ('prerequisites', 'risks', 'alternatives', 'pharmacy_conditions'):
            items = row.get(field) or []
            if isinstance(items, list):
                for offset, item in enumerate(items):
                    check((*parent, field, offset), item, parent)
        parameters = row.get('parameters') or []
        if isinstance(parameters, list):
            for offset, parameter in enumerate(parameters):
                conditions = parameter.get('conditions') if isinstance(parameter, dict) else None
                if isinstance(conditions, list):
                    for condition_index, item in enumerate(conditions):
                        check((*parent, 'parameters', offset, 'conditions', condition_index), item, parent)

    for section in ('assessment', 'proposed_actions', 'decision_gaps'):
        rows = value.get(section) or []
        if not isinstance(rows, list):
            continue
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            if section == 'assessment':
                check((section, index, 'statement'), row.get('statement'), (section, index))
            elif section == 'proposed_actions':
                check_action(section, index, row)
            else:
                for field in ('missing_information', 'why_it_matters', 'how_to_obtain', 'decision_branch'):
                    check((section, index, field), row.get(field), (section, index))

    details = value.get('specialty_details') or {}
    if not isinstance(details, dict):
        return problems
    assessment_fields = {
        'neurosurgery': ('procedure_goals', 'urgency', 'operative_conditions_and_risks'),
        'oncology_pharmacy': ('interactions', 'perioperative_conditions', 'monitoring'),
    }.get(role, ())
    for field in assessment_fields:
        rows = details.get(field)
        if isinstance(rows, dict):
            check(('specialty_details', field, 'statement'), rows.get('statement'), None)
            continue
        rows = rows if isinstance(rows, list) else []
        for index, row in enumerate(rows):
            if isinstance(row, dict):
                check(('specialty_details', field, index, 'statement'), row.get('statement'),
                      ('specialty_details', field, index))
    if role == 'oncology_pharmacy':
        checks = details.get('checks') or []
        if isinstance(checks, list):
            for index, row in enumerate(checks):
                if isinstance(row, dict):
                    check(('specialty_details', 'checks', index, 'assessment'), row.get('assessment'),
                          ('specialty_details', 'checks', index))
    if role == 'radiation':
        plans = details.get('plans') or []
        if isinstance(plans, list):
            for index, plan in enumerate(plans):
                if not isinstance(plan, dict):
                    continue
                for field in ('total_dose', 'dose_per_fraction', 'fractions'):
                    parameter = plan.get(field)
                    conditions = parameter.get('conditions') if isinstance(parameter, dict) else None
                    if isinstance(conditions, list):
                        for offset, item in enumerate(conditions):
                            check(('specialty_details', 'plans', index, field, 'conditions', offset), item,
                                  ('specialty_details', 'plans', index))
    return problems


def chair_task_adequacy(draft, specialists):
    from .decision import independent_judgment_targets

    content = chair_content_problems(draft)
    targets = independent_judgment_targets(specialists)
    covered = {role for role, paths in targets.items()
               if any(item.target in paths for item in draft.specialist_dispositions)}
    missing = sorted(targets.keys() - covered)
    return {
        'content_adequate': not content,
        'content_findings': [problem.record() for problem in content],
        'specialist_integration_complete': bool(targets) and not missing,
        'independent_specialty_count': len(targets),
        'covered_independent_specialties': sorted(covered),
        'missing_independent_specialties': missing,
        'clinical_correctness': 'REQUIRES CLINICAL REVIEW',
    }
