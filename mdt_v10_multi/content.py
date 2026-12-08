from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter

from mdt_v10.dates import latest_date

from .validation import Problem, is_verbatim_patient_statement


PLACEHOLDERS = {'n/a', 'na', 'none', 'null', 'unknown', 'tbd', 'todo', 'no action', 'no further action',
                'not applicable', '无', '暂无', '待定', '未知', '略', '同上', '无行动', '无需处理'}
SHORT_REVIEW = {'观察', '禁食', '停药', '转诊', '左侧'}
OBSERVATION_LABELS = ('anatomical_compartment', 'comparison_target')
WORD = re.compile(r'[a-z0-9\u3400-\u9fff]', re.IGNORECASE)
ENGLISH_TOKEN = re.compile(r'[a-z]+(?:[-_][a-z]+)?', re.IGNORECASE)
TRAILING_FRAGMENT = re.compile(r'(?:[,，:：;；]|\b(?:and|or|with|because|for|to))$', re.IGNORECASE)
OUTPUT_CLOSURE_CLAUSE = re.compile(
    r'完|完成|完毕|终|止|停止|结束|eof|已足|到此为止|留空|无附注|留白保持|字数已够'
    r'|确认结束|不再(?:展开|赘述|追加|重复)|(?:本行|本条|此处|此段)(?:完|完成|结束|终止)',
    re.IGNORECASE,
)


def _repeated_output_closure(text):
    """Detect a terminal run of detached output markers, including varied wording."""
    count = 0
    for clause in reversed(re.split(r'[。.!！？?；;\n]+', text)):
        clause = clause.strip()
        if not clause:
            continue
        if not OUTPUT_CLOSURE_CLAUSE.fullmatch(clause):
            return False
        count += 1
        if count >= 3:
            return True
    return False


def _repetition(text):
    compact = re.sub(r'\s+', '', text)
    grams = [compact[i:i + 24] for i in range(max(0, len(compact) - 23))]
    if grams and 1 - len(set(grams)) / len(grams) >= 0.2:
        return True
    sentences = [re.sub(r'\s+', '', row) for row in re.split(r'[。！？!?；;\n]+|\.(?=\s|$)', text)]
    counts = Counter(row for row in sentences if WORD.search(row))
    if max(counts.values(), default=0) >= 2:
        return True
    for sentence in sentences:
        clauses = re.split(r'[，,]+', sentence)
        if any(left == right and WORD.search(left) for left, right in zip(clauses, clauses[1:])):
            return True
    return False


def _is_serialized_structure(text):
    text = text.rstrip('。.!！?？').strip()
    if text.startswith(('```', '~~~')) and text.endswith(text[:3]):
        _, _, text = text[3:-3].partition('\n')
    text = text.strip().strip('`').strip().rstrip('。.!！?？').strip()
    if not text.startswith(('{', '[', '"')) or not text.endswith(('}', ']', '"')):
        return False
    try:
        value = json.loads(text)
        if isinstance(value, str) and value.lstrip().startswith(('{', '[')):
            value = json.loads(value)
        return isinstance(value, (dict, list))
    except (ValueError, RecursionError):
        return False


def assess_content(value, *, review_short_chinese=True, review_single_english=True, observation_label=None):
    if not isinstance(value, str):
        return 'degenerate', 'content must be a string'
    text = unicodedata.normalize('NFKC', value)
    if observation_label and text != ''.join(text.splitlines()):
        return 'degenerate', 'the observation label must fit on one line'
    if _is_serialized_structure(value.strip()) or (text != value and _is_serialized_structure(text.strip())):
        return 'degenerate', 'a serialized object or list does not complete this narrative field'
    text = text.strip()
    semantic = text.rstrip('。.!！?？').strip()
    compact = re.sub(r'\s+', '', semantic)
    if not compact or not WORD.search(compact):
        return 'degenerate', 'content is blank or contains only punctuation'
    if not re.search(r'[a-z\u3400-\u9fff]', compact, re.IGNORECASE):
        if (observation_label == 'comparison_target' and re.fullmatch(r'\d{4}(?:-\d{2}){0,2}', semantic)
                and latest_date(semantic)):
            return 'adequate', None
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
    if _repetition(text) or _repeated_output_closure(text):
        return 'degenerate', 'content contains a repetition loop'
    if TRAILING_FRAGMENT.search(semantic):
        return 'degenerate', 'content ends as an incomplete fragment'
    if observation_label != 'anatomical_compartment' and len(compact) == 1 and re.fullmatch(r'[\u3400-\u9fff]', compact):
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
                                    review_single_english=review_single_english,
                                    observation_label=path[-1] if path[-1] in OBSERVATION_LABELS else None)
    if status == 'adequate':
        return None
    label = 'DEGENERATE' if status == 'degenerate' else 'NEEDS_REVIEW'
    return Problem(path, f'{label}: {reason}; supply a complete task-specific statement.', str, isolate,
                   category=f'content_{status}')


def chair_content_problems(value, *, patient_text=None):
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
            if section == 'timeline' and is_verbatim_patient_statement(row, patient_text):
                continue
            location = (section, index) if isolatable else None
            for field in fields:
                problem = content_problem((section, index, field), row.get(field), isolate=location,
                                          review_short_chinese=section not in {'current_status', 'timeline'},
                                          review_single_english=section != 'timeline')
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


# Source references, observation dates, measurements and evidence excerpts have
# their own validation boundaries.
_FACT_FIELDS = ('statement', *OBSERVATION_LABELS)
_GAP_FIELDS = ('missing_information', 'why_it_matters', 'how_to_obtain',
               'decision_branch', 'responsible_specialty')
_ACTION_LISTS = ('prerequisites', 'risks', 'alternatives', 'pharmacy_conditions')
_CHECK_FIELDS = ('assessment', 'target_note')
_MEDICATION_FIELDS = (('actual_use',), ('historical_relevance',), ('component', 'name'),
                      ('component', 'route'), ('component', 'formulation'))
_COMPONENT_FIELDS = ('name', 'route', 'formulation')


def _fields_at(prefix, fields):
    return [(*prefix, field) for field in fields]


def _content_leaves(node, pattern, path=()):
    if not pattern:
        if isinstance(node, str):
            yield path, node
        return
    head, *tail = pattern
    if head == '*' and isinstance(node, list):
        for index, item in enumerate(node):
            yield from _content_leaves(item, tail, (*path, index))
    elif isinstance(node, dict) and head in node:
        yield from _content_leaves(node[head], tail, (*path, head))


def _content_at(value, patterns, *, allow_short=False, isolate=False):
    for pattern in patterns:
        for path, text in _content_leaves(value, pattern):
            row = None
            if isolate:
                for end, part in enumerate(path, start=1):
                    if isinstance(part, int):
                        row = path[:end]
                        break
            normalized = unicodedata.normalize('NFKC', text).strip().casefold().rstrip('。.!！?？').strip()
            if normalized == path[-1] or re.fullmatch(r'[a-z]', normalized):
                yield Problem(path, 'DEGENERATE: supply complete clinical content for this field.',
                              str, row, category='content_degenerate')
            elif problem := content_problem(path, text, isolate=row, review_short_chinese=not allow_short,
                                            review_single_english=not allow_short):
                yield problem


def _action_patterns(prefix):
    return [
        *_fields_at(prefix, ('action', 'rationale')),
        *((*prefix, field, '*') for field in _ACTION_LISTS),
        (*prefix, 'parameters', '*', 'conditions', '*'),
    ]


def _action_label_patterns(prefix):
    return [
        (*prefix, 'procedure'),
        (*prefix, 'procedure', 'name'),
        *_fields_at((*prefix, 'components', '*'), _COMPONENT_FIELDS),
    ]


def specialist_content_problems(value, role):
    if hasattr(value, 'model_dump'):
        value = value.model_dump(mode='json')
    if not isinstance(value, dict):
        return []
    problems = []
    common = [
        ('assessment', '*', 'statement'),
        *_action_patterns(('proposed_actions', '*')),
        *_fields_at(('decision_gaps', '*'), _GAP_FIELDS[:-1]),
    ]
    labels_and_facts = [
        *_fields_at(('patient_findings', '*'), _FACT_FIELDS),
        *_fields_at(('evidence_uses', '*'), ('claim', 'population_match', 'disease_compartment',
                                           'treatment_line', 'endpoint')),
        ('evidence_uses', '*', 'limitations', '*'),
        ('decision_gaps', '*', 'responsible_specialty'),
        ('limitations', '*'),
        *_action_label_patterns(('proposed_actions', '*')),
    ]
    detail_content = {
        'imaging': _fields_at(('lesions', '*'), (*_FACT_FIELDS, 'location', 'imaging_appearance')),
        'primary_oncology': [
            *_fields_at(('cancer_type',), _FACT_FIELDS),
            *_fields_at(('episodes', '*'), ('treatment_line', 'stop_reason')),
            *_fields_at(('episodes', '*', 'components', '*'), _COMPONENT_FIELDS),
            *_fields_at(('episodes', '*', 'responses', '*'), _FACT_FIELDS),
            *(('actual_medications', '*', *path) for path in _MEDICATION_FIELDS),
        ],
        'molecular_pathology': _fields_at(('results', '*'), _FACT_FIELDS),
        'radiation': [
            *_fields_at(('prior_irradiation', '*'), _FACT_FIELDS),
            *_fields_at(('plans', '*'), ('technique', 'target')),
        ],
        'oncology_pharmacy': [
            *(('reconciled_medications', '*', *path) for path in _MEDICATION_FIELDS),
            ('checks', '*', 'target_note'),
        ],
    }
    detail_decisions = {
        'neurosurgery': [('procedure_goals', '*', 'statement'), ('urgency', 'statement'),
                        ('operative_conditions_and_risks', '*', 'statement')],
        'radiation': [('plans', '*', field, 'conditions', '*')
                      for field in ('total_dose', 'dose_per_fraction', 'fractions')],
        'oncology_pharmacy': [('checks', '*', 'assessment'),
                             *((field, '*', 'statement')
                               for field in ('interactions', 'perioperative_conditions', 'monitoring'))],
    }
    problems.extend(_content_at(value, common, isolate=True))
    labels_and_facts.extend(('specialty_details', *path) for path in detail_content.get(role, []))
    problems.extend(_content_at(value, labels_and_facts, allow_short=True, isolate=True))
    problems.extend(_content_at(value, [('specialty_details', *path) for path in detail_decisions.get(role, [])],
                                isolate=True))
    return problems


def stage_content_problems(value, stage, *, patient_text=None):
    if stage == 'prepare':
        patterns = [
            *_fields_at(('patient_findings', '*'), _FACT_FIELDS),
            *(('actual_medications', '*', *path) for path in _MEDICATION_FIELDS),
            *_fields_at(('decision_gaps', '*'), _GAP_FIELDS),
            ('limitations', '*'),
        ]
        return list(_content_at(value, patterns, allow_short=True, isolate=True))
    if stage == 'pharmacy_delta':
        return list(_content_at(value, _fields_at(('checks', '*'), _CHECK_FIELDS), allow_short=True))
    if stage in {'evidence_auditor', 're_review'}:
        return list(_content_at(value, _fields_at(('findings', '*'), ('description', 'required_change')),
                                allow_short=True))
    if stage == 'revise':
        statement_sections = ('sequence', 'specialist_differences', 'specialist_dispositions')
        edited_sections = (*statement_sections, 'timeline', 'actions', 'decision_gaps', 'uncertainties')
        patterns = [
            *((section, '*', 'reason') for section in edited_sections),
            *((section, '*', 'replacement', 'statement') for section in statement_sections),
            *_fields_at(('timeline', '*', 'replacement'), _FACT_FIELDS),
            *_action_patterns(('actions', '*', 'replacement')),
            *_action_label_patterns(('actions', '*', 'replacement')),
            *_fields_at(('decision_gaps', '*', 'replacement'), _GAP_FIELDS),
            ('uncertainties', '*', 'replacement'),
        ]
        critical = [('current_status', '*', 'reason'), ('current_status', '*', 'replacement', 'statement'),
                    ('no_action_reason',)]
        timeline = value.get('timeline')
        quoted_timeline = {('timeline', index, 'replacement', 'statement')
                           for index, edit in enumerate(timeline if isinstance(timeline, list) else ())
                           if isinstance(edit, dict) and isinstance(edit.get('replacement'), dict)
                           and is_verbatim_patient_statement(edit['replacement'], patient_text)}
        return [*_content_at(value, critical, allow_short=True),
                *(problem for problem in _content_at(value, patterns, allow_short=True, isolate=True)
                  if problem.path not in quoted_timeline)]
    return []


def chair_task_adequacy(draft, specialists, *, patient_text=None):
    from .decision import independent_judgment_targets

    content = chair_content_problems(draft, patient_text=patient_text)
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
