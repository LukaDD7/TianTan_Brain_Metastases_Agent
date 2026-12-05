"""Row-level checks shared by partial intake and canonical role validation."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re
from typing import Any

from pydantic import BaseModel

from mdt_v10.llm import OutputValidationError
from .models import MolecularEvidenceQuery, NonEmpty, PRef, SearchTerm


@dataclass(frozen=True)
class Problem:
    path: tuple
    reason: str
    annotation: Any = str
    isolate: tuple | None = None
    members: tuple[str, ...] = ()
    category: str = 'field'
    dependent_rows: tuple[int, ...] = ()
    append_only: bool = False

    @property
    def fields(self):
        return [(*self.path, key) for key in self.members] or [self.path]

    def record(self):
        record = {'path': list(self.path), 'reason': self.reason, 'category': self.category,
                  'allowed_fields': [list(path) for path in self.fields]}
        if self.dependent_rows:
            record['append_edits_for_original_rows'] = list(self.dependent_rows)
        if self.append_only:
            record['append_only'] = True
        return record


class LocalError(OutputValidationError):
    def __init__(self, *problems):
        self.problems = problems
        super().__init__(' | '.join(f'{location(p.path)}: {p.reason}' for p in problems))


def location(path):
    return '/'.join(map(str, path))


def action_reason_problem(actions, no_action_reason):
    if actions and no_action_reason is not None:
        return Problem(('no_action_reason',), 'Clear no_action_reason when an action is present.', type(None))


def decision_content_problem(actions, reason):
    if not actions and (reason is None or isinstance(reason, str) and not reason.strip()):
        return Problem(('no_action_reason',),
                       'Provide sourced actions, or provide no_action_reason when there is no justified action.', NonEmpty)


def require_decision_content(actions, reason):
    if issue := decision_content_problem(actions, reason):
        raise OutputValidationError(issue.reason)


def dependent_edit_problem(section, original_rows):
    return Problem((section,), 'Add an edit for each affected original item. Preserve its clinical context.',
                   category='dependent_edits', dependent_rows=tuple(sorted(original_rows)))


def disposition_problems(differences, dispositions, active, allowed):
    for i, item in enumerate(differences):
        roles = item.get('roles') if isinstance(item, dict) else None
        if isinstance(roles, list) and all(isinstance(role, str) for role in roles) and set(roles) - active:
            row = ('specialist_differences', i)
            yield Problem((*row, 'roles'), 'Select the completed specialties involved in this difference.', list[str], row)
    counts = Counter(item['target'] for item in dispositions if isinstance(item, dict)
                     and isinstance(item.get('target'), str))
    for i, item in enumerate(dispositions):
        target = item.get('target') if isinstance(item, dict) else None
        if not isinstance(target, str):
            continue
        if (target not in allowed or counts[target] > 1
                or item.get('disposition') in ('correct', 'decline', 'no_effect') and target.count('/') < 2):
            row = ('specialist_dispositions', i)
            yield Problem((*row, 'target'), 'Choose a distinct applicable S ID. Correct or decline a specific original item.', str, row)


INLINE_REF = re.compile(r'(?<![A-Za-z0-9])([PE]\d{4})(?![A-Za-z0-9])')
TEST_NOT_PERFORMED = re.compile(
    r'未(?:行|做|进行|开展|接受).{0,24}(?:检测|测序|活检|NGS|PCR|FISH|免疫组化)|'
    r'(?:检测|测序|NGS|PCR|FISH|免疫组化).{0,12}(?:未做|未进行|未开展)|'
    r'\b(?:not (?:tested|performed|done)|testing was not performed)\b', re.IGNORECASE)
SPECULATIVE_ASSAY = re.compile(
    r'(?:可能|疑似|推测|或为).{0,18}(?:免疫组化|测序|蛋白|RNA|NGS|PCR|FISH|检测方法)|'
    r'(?:may|might|likely)\b.{0,25}\b(?:IHC|PCR|NGS|FISH|sequencing)\b', re.IGNORECASE)
STATUS_CLAUSE = re.compile(r'[。；;！？!?\n]|\.(?=\s|$)|但(?:是)?|而|且|\b(?:but|whereas|however|while)\b', re.IGNORECASE)
STATUS_UNCERTAINTY = re.compile(r'无法(?:确认|判断)|不能(?:确认|判定|排除)|不确定|疑似|疑为|假设|如果|'
                                r'\b(?:cannot confirm|cannot rule out|unclear whether|suspected|if|might)\b', re.IGNORECASE)
STATUS_CONNECTOR = (r'\s*(?:(?:检测|测序|结果|表达|呈|提示|为|显示)\s*|'
                    r'(?:test(?:ing)?|result(?:s)?|expression|was|were|is|reported as)\b\s*)*[:：=]?\s*')
RESULT_STATUS = {
    'positive': (r'(?<!未)检出|(?<!未)检测到|(?<!not )\bdetected\b',
                 r'阳性|检出|\(\s*\+\s*\)|\b(?:positive|detected)\b'),
    'negative': (r'未检出|未发现|\bnot detected\b',
                 r'阴性|未检出|野生型|\(\s*[-−]\s*\)|\b(?:negative|not detected|wild[- ]type)\b'),
    'pending': (r'等待|待(?:行|查)|\bpending\b', r'待(?:报告|回报|出结果|行|查)|尚待|\b(?:pending|awaited)\b'),
    'not_performed': (r'未(?:行|做|进行|开展|接受|测)|\b(?:no testing for|did not test)\b',
                      r'未(?:做|行|检测|进行|开展)|\bnot (?:tested|performed|done)\b'),
}


def _status_subject(text, name):
    if not isinstance(name, str) or not name.strip():
        return None
    name = name.strip()
    start = r'(?<![a-z0-9])' if re.match(r'[a-z0-9]', name, re.IGNORECASE) else ''
    end = r'(?![a-z0-9])' if re.search(r'[a-z0-9]$', name, re.IGNORECASE) else ''
    return re.search(start + re.escape(name) + end, text, re.IGNORECASE)


def _test_status_supported(row, quote, source, status):
    subject = row.get('alteration') or row.get('assay')
    if not subject or quote is not None and not isinstance(quote, str):
        return False
    qualifiers = [row[field] for field in ('assay', 'specimen') if row.get(field)]
    prefix, suffix = RESULT_STATUS[status]
    for span in source:
        if quote is not None and quote not in span:
            continue
        snippets = STATUS_CLAUSE.split(quote) if quote is not None else [None]
        for clause in STATUS_CLAUSE.split(span):
            if STATUS_UNCERTAINTY.search(clause):
                continue
            for snippet in snippets:
                excerpt = clause if snippet is None else snippet.strip()
                if not excerpt or excerpt not in clause or not all(_status_subject(excerpt, name) for name in qualifiers):
                    continue
                match = _status_subject(excerpt, subject)
                if match is None:
                    continue
                before, after = excerpt[:match.start()], excerpt[match.end():]
                assay = row.get('assay')
                if assay and assay != subject:
                    after = re.sub(r'^\s*' + re.escape(assay), '', after, count=1, flags=re.IGNORECASE)
                if (re.search(rf'(?:{prefix})\s*$', before, re.IGNORECASE)
                        or re.match(rf'{STATUS_CONNECTOR}(?:{suffix})', after, re.IGNORECASE)):
                    return True
    return False


def molecular_result_problems(row, path, patient):
    refs = row.get('p_refs')
    source = [patient[ref] for ref in (refs if isinstance(refs, list) else [])
              if isinstance(ref, str) and ref in patient]
    status, quote = row.get('result_status'), row.get('status_excerpt')
    statement, assay = row.get('statement'), row.get('assay')
    reasons = []
    if isinstance(assay, str) and not any(_status_subject(span, assay) for span in source):
        reasons.append('Use the documented assay name or null.')
    if isinstance(statement, str) and SPECULATIVE_ASSAY.search(statement) and not any(statement in span for span in source):
        reasons.append('Keep hypothetical assay methods in an explicitly conditional assessment or decision gap.')
    if status == 'not_documented' and row.get('certainty', 'reported') != 'uncertain':
        reasons.append('Use uncertain for an undocumented test or result.')
    asserted = 'not_performed' if status == 'not_tested' else status
    if isinstance(asserted, str) and asserted in RESULT_STATUS:
        if (asserted in ('negative', 'not_performed') and not quote
                or not _test_status_supported(row, quote, source, asserted)):
            reasons.append('Quote the verbatim status assertion in status_excerpt, including the same marker or '
                           'assay and the stated specimen. If the matching assertion is absent, report the result as unknown.')
    if isinstance(statement, str) and status not in ('not_performed', 'not_tested') and TEST_NOT_PERFORMED.search(statement):
        reasons.append('Keep the statement and status consistent. Describe absent documentation as unknown.')
    if reasons:
        yield Problem(path, ' '.join(reasons), isolate=path, category='molecular_fact')


def validate_refs(value, patient_ids, evidence_ids):
    visible = patient_ids | evidence_ids

    def visit(node):
        if isinstance(node, dict):
            for field, child in node.items():
                if field in {'p_refs', 'e_refs'}:
                    allowed = patient_ids if field == 'p_refs' else evidence_ids
                    if not isinstance(child, list) or any(not isinstance(ref, str) or ref not in allowed for ref in child):
                        raise OutputValidationError(f'{field} contains a reference outside the visible source view')
                    if len(child) != len(set(child)):
                        raise OutputValidationError(f'{field} contains a duplicate source reference')
                visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)
        elif isinstance(node, str) and set(INLINE_REF.findall(node)) - visible:
            raise OutputValidationError('inline reference outside the visible source view')

    visit(value.model_dump(mode='json') if isinstance(value, BaseModel) else value)


def task_problems(task, row, catalog):
    """Evaluate only rules whose operands are independently readable."""
    provider = task.get('provider')
    terms = task.get('external_terms', [])
    fallback = task.get('fallback_terms', [])
    if provider == 'guideline':
        ids = task.get('corpus_ids', [])
        if isinstance(ids, list) and all(isinstance(key, str) for key in ids) and set(ids) - catalog:
            yield Problem((*row, 'corpus_ids'), 'use exact IDs from available_guidelines, or [] for cross-corpus search', list[str], row)
    if provider == 'pubmed':
        if not terms:
            yield Problem((*row, 'external_terms'), 'PubMed requires controlled search terms', list[SearchTerm], row)
        purpose = task.get('fallback_purpose')
        if fallback and isinstance(fallback, list) and isinstance(terms, list) and all(
                isinstance(term, str) for term in [*terms, *fallback]):
            if not isinstance(purpose, str) or not purpose.strip() or set(fallback) >= set(terms):
                yield Problem((*row, 'fallback_terms'), 'Fallback requires a medical purpose and a reformulation beyond adding terms; omit unused fallback with []', list[SearchTerm], row)
    if provider == 'oncokb':
        if not task.get('molecular'):
            yield Problem((*row, 'molecular'), 'OncoKB requires an explicit sourced molecular result', MolecularEvidenceQuery, row)
        if not task.get('p_refs'):
            yield Problem((*row, 'p_refs'), 'supply the P source for the molecular result', list[PRef], row)


def pharmacy_check_problems(checks, targets, field):
    counts = Counter(c['target'] for c in checks if isinstance(c, dict) and isinstance(c.get('target'), str))
    for i, check in enumerate(checks):
        if not isinstance(check, dict) or not isinstance(check.get('target'), str):
            continue
        row = (*field, i)
        target = targets.get(check['target'])
        if target is None or counts[check['target']] > 1:
            yield Problem((*row, 'target'), 'the check must refer to a distinct supplied pharmacy target', str, row)
        sources = check.get('p_refs')
        if (target and not target.patient_source_unbound
                and isinstance(sources, list) and all(isinstance(ref, str) for ref in sources)):
            if not set(sources).intersection(target.p_refs):
                yield Problem((*row, 'p_refs'), 'pharmacy check must cite a patient source from the target', list[PRef], row)
