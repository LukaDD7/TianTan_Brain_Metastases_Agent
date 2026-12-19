"""Row-level checks shared by partial intake and canonical role validation."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re
from typing import Any
from unicodedata import normalize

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
STATUS_CLAUSE = re.compile(r'[。；;\n]|(?<=[！？!?])|\.(?=\s|$)|但(?:是)?|而|且|\b(?:but|whereas|however|while)\b',
                           re.IGNORECASE)
STATUS_UNCERTAINTY = re.compile(r'(?:无法|不能|未能|尚未|未予|未)(?:确认|判断|判定|证实|核实|排除)|不确定|疑似|疑为|假设|如果|'
                                r'(?:结果|阳性|阴性)(?:尚)?待(?:确认|核实|排除)|'
                                r'阳性\s*(?:或者?|还是)\s*阴性|阴性\s*(?:或者?|还是)\s*阳性|'
                                r'是否(?:检出|检测到|阳性|阴性)|(?:阳性|阴性)与否|可能|倾向|待排|[?？]|'
                                r'\b(?:cannot confirm|cannot rule out|not confirmed|unconfirmed|whether|suspected|'
                                r'possible|possibly|if|might|positive or negative|negative or positive)\b',
                                re.IGNORECASE)
STATUS_CONTROL = re.compile(r'对照|质控|\bcontrols?\b', re.IGNORECASE)
CONTROL_HEADING = re.compile(r'(?:(?:对照|质控)(?:组)?(?:结果|记录)?(?:如下|见下)?|\bcontrols?)\s*[:：]?\s*$',
                             re.IGNORECASE)
STATUS_FRAGMENT = re.compile(r'[，,]')
STATUS_RETROSPECTIVE = re.compile(
    r'^\s*(?:(?:(?:以上|上述)(?:结果|陈述|结论|表述|内容)?|(?:该|此)?(?:最终|正式)?(?:结果|结论))\s*(?:均|仅|尚)?(?:为|系|是)?\s*'
    r'(?:假设|示例|待(?:确认|核实)|未(?:确认|核实)|'
    r'(?:仍|尚)?(?:需|须)(?:由)?(?:实验室)?(?:确认|核实)(?=\s*(?:$|[。；;!?！？])))|'
    r'(?:the above|(?:the|this) result|this statement)\s+(?:is|was|remains)\s+(?:hypothetical|unconfirmed|an example)\b)',
    re.IGNORECASE)
SPECIMEN_UNAVAILABLE = re.compile(r'未(?:取材|采样|送检)|\bnot (?:sampled|submitted|biopsied)\b', re.IGNORECASE)
SPECIMEN_INTRO = re.compile(r'\s*(?:[^():]+:\s*)?(?:(?:患者|本例|本次|来自|取自)\s*的?\s*)?')
SPECIMEN_HEADING = re.compile(r'\s*(?:(?:记录|报告|显示|提示|示)(?:[^():]{1,24}形态)?|reported|showed)?\s*:?\s*',
                              re.IGNORECASE)
MARKER_HEADING = re.compile(r'\s*(?:(?:\w{0,20}(?:标记|标志物)|(?:bio)?marker)\s*[:：]?\s*)?$', re.IGNORECASE)
STATUS_CONNECTOR = (r'\s*(?:(?:检测|测序|结果|表达|呈|提示|为|显示|报告|记录|测得|证实|确认|免疫组化)\s*|'
                    r'(?:test(?:ing)?|result(?:s)?|expression|was|were|is|reported as|NGS|IHC|PCR|FISH)\b\s*)*[:：=]?\s*')
VARIANT_RESULT_HEADING = re.compile(r'(?:(?:分子|基因)?(?:检测|测序)|分子|基因)结果\s*:\s*$|'
                                    r'\b(?:sequencing|molecular) results?\s*:\s*$', re.IGNORECASE)
VARIANT_FREQUENCY = re.compile(r'\s*(?:突变|变异|融合)?\s*\(\s*(?:(?:突变|变异|融合)(?:率|频率|丰度)?|'
                               r'VAF|allele frequency)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*%\s*\)\s*', re.IGNORECASE)
NON_MEASURED_VALUE = re.compile(r'参考(?:范围|值)|示例|阈值|界值|检出限|'
                                r'\b(?:example|reference range|threshold|cutoff|limit of detection)\b', re.IGNORECASE)
NON_RESULT_CONTEXT = re.compile(r'拟(?:行|做|检测)|计划(?:检测|测序|行)|未见|未检出|未检测到|阴性|'
                                r'\b(?:planned|negative|not detected)\b', re.IGNORECASE)
NEGATED_DETECTION = re.compile(r'未(?:见|能|检出|检测到)|(?:没有|无)(?:明确)?证据|不支持|'
                                r'\b(?:no|not|without)\b', re.IGNORECASE)
MOLECULAR_STATUS_TEXT = {
    'positive': '病历记录该检测结果为阳性或检出。',
    'negative': '病历记录该检测结果为阴性或未检出。',
    'pending': '病历记录该检测或结果待完成。',
    'not_performed': '病历明确记载该检测未实施。',
    'not_documented': '所引病历未记录该检测或结果。',
    'uncertain': '所引病历中，该检测或结果的状态待核实。',
    'unavailable': '该检测结果当前不可核实。',
}
MOLECULAR_RESULT_RUNTIME_FIELDS = ('statement', 'certainty', 'anatomical_compartment', 'comparison_target', 'status_excerpt')
RESULT_STATUS = {
    'positive': (r'(?<!未)检出|(?<!未)检测到|(?<!not )\bdetected\b',
                 r'阳性|检出|\(\s*\+\s*\)|\b(?:positive|detected)\b'),
    'negative': (r'未检出|未检测到|未发现|\bnot detected\b',
                 r'阴性|未检出|未检测到|野生型|\(\s*[-−]\s*\)|\b(?:negative|not detected|wild[- ]type)\b'),
    'pending': (r'等待|待(?:行|查)|\bpending\b', r'待(?:报告|回报|出结果|行|查)|尚待|\b(?:pending|awaited)\b'),
    'not_performed': (r'未(?:行|做|进行|开展|接受|测)|\b(?:no testing for|did not test)\b',
                      r'未(?:做|行|检测(?!到)|进行|开展)|\bnot (?:tested|performed|done)\b'),
}


def _status_subject(text, name):
    if not isinstance(name, str) or not name.strip():
        return None
    name = normalize('NFKC', name.strip())
    start = r'(?<![a-z0-9])' if re.match(r'[a-z0-9]', name, re.IGNORECASE) else ''
    end = r'(?![a-z0-9])' if re.search(r'[a-z0-9]$', name, re.IGNORECASE) else ''
    return re.search(start + re.escape(name) + end, text, re.IGNORECASE)


def _specimen_subject(text, name):
    match = _status_subject(text, name)
    return match if match and SPECIMEN_INTRO.fullmatch(text[:match.start()]) else None


def _parenthetical_start(text):
    depth = 0
    for index in range(len(text) - 1, -1, -1):
        if text[index] == ')':
            depth += 1
        elif text[index] == '(':
            if depth == 0:
                return index + 1
            depth -= 1
    return 0


def _reported_variant_frequency(before, after, sentence, specimen, assay):
    heading = VARIANT_RESULT_HEADING.search(before)
    if (not heading or STATUS_UNCERTAINTY.search(sentence) or STATUS_CONTROL.search(sentence)
            or NON_MEASURED_VALUE.search(sentence) or NON_RESULT_CONTEXT.search(before)):
        return False
    if specimen:
        label = before[:heading.start()].strip()
        sample = re.escape(normalize('NFKC', specimen).strip())
        method = r'(?:\s*' + re.escape(normalize('NFKC', assay).strip()) + r')?' if assay else ''
        if not re.fullmatch(sample + method, label, re.IGNORECASE):
            return False
    measurement = VARIANT_FREQUENCY.fullmatch(after)
    return bool(measurement and 0 < float(measurement[1]) <= 100)


def _status_link(text, status_prefix):
    text = re.sub(rf'(?:{status_prefix})\s*$', '', text, flags=re.IGNORECASE)
    return bool(re.fullmatch(STATUS_CONNECTOR, text, re.IGNORECASE)
                or VARIANT_RESULT_HEADING.fullmatch(text.strip()))


def _matching_status_excerpts(row, quote, source, status):
    subject = row.get('alteration') or row.get('assay')
    if not subject or quote is not None and not isinstance(quote, str):
        return
    assay, specimen = row.get('assay'), row.get('specimen')
    prefix, suffix = RESULT_STATUS[status]
    for span in source:
        if quote is not None and quote not in span:
            continue
        clauses = [clause for clause in STATUS_CLAUSE.split(span) if clause.strip()]
        for clause_index, sentence in enumerate(clauses):
            if clause_index + 1 < len(clauses) and STATUS_RETROSPECTIVE.match(clauses[clause_index + 1]):
                continue
            if clause_index:
                previous_clause = clauses[clause_index - 1]
                if CONTROL_HEADING.search(previous_clause) or NON_MEASURED_VALUE.search(previous_clause):
                    continue
            selected = sentence if quote is None else next((part for part in STATUS_CLAUSE.split(quote)
                                                             if part.strip() and part.strip() in sentence), '')
            original = sentence.strip()
            selected = normalize('NFKC', selected)
            sentence = normalize('NFKC', sentence)
            if specimen and not _status_subject(selected, specimen):
                continue
            fragments = STATUS_FRAGMENT.split(sentence)
            # A retrospective qualifier covers preceding text in this clause.
            qualifier_index = max((i for i, part in enumerate(fragments) if STATUS_RETROSPECTIVE.match(part)), default=-1)
            fragments = fragments[qualifier_index + 1:]
            for i, fragment in enumerate(fragments):
                notes = re.findall(r'\(([^()]*)\)', fragment)
                if (STATUS_UNCERTAINTY.search(fragment) or STATUS_CONTROL.search(fragment)
                        or NON_MEASURED_VALUE.search(fragment) or any(map(STATUS_RETROSPECTIVE.match, notes))):
                    continue
                match = _status_subject(fragment, subject)
                if match is None:
                    continue
                before, after = fragment[:match.start()], fragment[match.end():]
                scope_start = _parenthetical_start(before)
                before = before[scope_start:]
                if status == 'positive' and NEGATED_DETECTION.search(before):
                    continue
                sample = _specimen_subject(before, specimen)
                method = _status_subject(before, assay)
                method_after = _status_subject(after, assay)
                status_start = method_after.end() if method_after and not after[:method_after.start()].strip() else 0
                if assay and subject != assay:
                    direct_method = (method and not _parenthetical_start(before[:method.start()])
                                     and _status_link(before[method.end():], prefix))
                    if not (direct_method or status_start):
                        continue
                if sample:
                    sample_link = before[sample.end():]
                    if method and method.start() >= sample.end():
                        sample_link = before[sample.end():method.start()] + before[method.end():]
                    if not _status_link(sample_link.removeprefix('的'), prefix):
                        continue
                if specimen and not sample:
                    if scope_start:
                        continue
                    prior = fragments[i - 1] if i else ''
                    heading = _specimen_subject(prior, specimen)
                    if (not heading or not SPECIMEN_HEADING.fullmatch(prior[heading.end():])
                            or STATUS_UNCERTAINTY.search(prior) or STATUS_CONTROL.search(prior)
                            or SPECIMEN_UNAVAILABLE.search(prior)
                            or not MARKER_HEADING.fullmatch(before)):
                        continue
                left = re.search(rf'(?:{prefix})\s*$', before, re.IGNORECASE)
                right = re.match(rf'{STATUS_CONNECTOR}(?:{suffix})', after[status_start:], re.IGNORECASE)
                if (not right and status == 'positive' and not scope_start
                        and _reported_variant_frequency(before, after[status_start:], sentence, specimen, assay)
                        and fragment.strip() in selected):
                    yield original
                    break
                if left or right:
                    assertion = (left.group() + match.group()) if left else (match.group() + after[:status_start + right.end()])
                    if assertion in selected:
                        yield original
                        break


def _test_status_supported(row, quote, source, status):
    return next(_matching_status_excerpts(row, quote, source, status), None) is not None


def _molecular_sources(row, patient):
    refs = row.get('p_refs')
    return [patient[ref] for ref in (refs if isinstance(refs, list) else [])
            if isinstance(ref, str) and ref in patient]


def bind_molecular_result_excerpt(row, patient):
    status = row['result_status']
    if status not in RESULT_STATUS:
        return None
    source = _molecular_sources(row, patient)
    matches = set(_matching_status_excerpts(row, None, source, status))
    if len(matches) == 1 and not any(_test_status_supported(row, None, source, other)
                                      for other in RESULT_STATUS if other != status):
        return next(iter(matches))
    return None


def molecular_result_problems(row, path, patient, *, require_excerpt=False):
    source = _molecular_sources(row, patient)
    status, quote = row.get('result_status'), row.get('status_excerpt')
    statement, assay = row.get('statement'), row.get('assay')
    reasons = []
    for field in ('alteration', 'specimen', 'assay'):
        value = row.get(field)
        if isinstance(value, str) and not any(_status_subject(normalize('NFKC', span), value) for span in source):
            reasons.append(f'Use the documented {field} name or null.')
    if quote is not None and (not isinstance(quote, str) or not any(quote in span for span in source)):
        reasons.append('Use a contiguous verbatim excerpt from a cited patient record.')
    if isinstance(statement, str) and SPECULATIVE_ASSAY.search(statement) and not any(statement in span for span in source):
        reasons.append('Keep hypothetical assay methods in an explicitly conditional assessment or decision gap.')
    if status == 'not_documented':
        if row.get('certainty', 'reported') != 'uncertain' or quote is not None:
            reasons.append('An undocumented test or result must remain uncertain without an excerpt.')
        if any(_test_status_supported(row, None, source, other) for other in RESULT_STATUS):
            reasons.append('The cited record gives a status for this subject. Use that documented status.')
        narrative_subject = {**row, 'specimen': None, 'assay': None if row.get('alteration') else assay}
        if isinstance(statement, str) and any(
                _test_status_supported(narrative_subject, None, [statement], other) for other in RESULT_STATUS):
            reasons.append('Describe the documentation gap. Put any actual result in a separate sourced row.')
    asserted = 'not_performed' if status == 'not_tested' else status
    if isinstance(asserted, str) and asserted in RESULT_STATUS:
        if ((require_excerpt or asserted in ('negative', 'not_performed')) and not quote
                or not _test_status_supported(row, quote, source, asserted)):
            reasons.append('Re-read the cited patient text. This row does not bind a unique result for the supplied '
                           'marker or assay, status and qualifiers. Copy the full linked specimen and assay labels, '
                           'including qualifiers, or use null for a qualifier that cannot be linked. If the status '
                           'itself lacks support, describe the uncertainty.')
        statement_subject = {**row, 'assay': None} if row.get('alteration') else row
        if isinstance(statement, str) and any(
                other != asserted and _test_status_supported(statement_subject, None, [statement], other)
                for other in RESULT_STATUS):
            reasons.append('Keep the narrative and structured result consistent for the same marker and specimen.')
    if isinstance(statement, str) and status not in ('not_performed', 'not_tested') and TEST_NOT_PERFORMED.search(statement):
        reasons.append('Keep the statement and status consistent. Describe absent documentation as unknown.')
    if reasons:
        yield Problem(path, ' '.join(reasons), isolate=path, category='molecular_fact')


def is_verbatim_patient_statement(row, patient_text):
    refs = row.get('p_refs')
    return (bool(patient_text) and isinstance(refs, list) and bool(refs)
            and all(isinstance(ref, str) and ref in patient_text for ref in refs)
            and len(refs) == len(set(refs))
            and row.get('statement') == '\n'.join(patient_text[ref] for ref in refs))


class MemoryReferenceError(OutputValidationError):
    def __init__(self, paths):
        self.paths = paths
        super().__init__('memory_ebm_violation: use only this case’s P and E to support clinical output')


def memory_reference_paths(value, *, exempt_fields=()):
    """Locate MEM references before the normal P/E validator can obscure their origin."""
    def visit(node, path):
        if isinstance(node, dict):
            for field, child in node.items():
                if path or field not in exempt_fields:
                    yield from visit(child, (*path, field))
        elif isinstance(node, list):
            for index, child in enumerate(node):
                yield from visit(child, (*path, index))
        elif isinstance(node, str) and 'mem-' in normalize('NFKC', node).casefold():
            yield path

    return list(visit(value.model_dump(mode='json') if isinstance(value, BaseModel) else value, ()))


def validate_refs(value, patient_ids, evidence_ids, *, patient_text=None, check_duplicates=True):
    visible = patient_ids | evidence_ids

    def visit(node):
        if isinstance(node, dict):
            for field, child in node.items():
                if field in {'p_refs', 'e_refs'}:
                    allowed = patient_ids if field == 'p_refs' else evidence_ids
                    if not isinstance(child, list) or any(not isinstance(ref, str) or ref not in allowed for ref in child):
                        raise OutputValidationError(f'{field} contains a reference outside the visible source view')
                    if check_duplicates and len(child) != len(set(child)):
                        raise OutputValidationError(f'{field} contains a duplicate source reference')
                if field == 'statement' and is_verbatim_patient_statement(node, patient_text):
                    continue  # A complete original record may contain literal specimen identifiers.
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
    if provider == 'guideline':
        ids = task.get('corpus_ids', [])
        if isinstance(ids, list) and all(isinstance(key, str) for key in ids) and set(ids) - catalog:
            yield Problem((*row, 'corpus_ids'), 'use exact IDs from available_guidelines, or [] for cross-corpus search', list[str], row)
    if provider == 'pubmed':
        if not terms:
            yield Problem((*row, 'external_terms'), 'PubMed requires controlled search terms', list[SearchTerm], row)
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
