"""Deterministic Chair input projection with an auditable retention boundary."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
import unicodedata


REFERENCE_FIELDS = {'source_id', 'p_refs', 'e_refs'}
HANDLED_TOP_LEVEL = {'evidence', 'upstream_opinions', 'independent_judgments'}
JUDGMENT_FIELDS = {
    'neurosurgery': {'procedure_goals', 'urgency', 'operative_conditions_and_risks'},
    'radiation': {'plans'},
    'oncology_pharmacy': {'checks', 'interactions', 'perioperative_conditions', 'monitoring'},
}
CLOSURE_PHRASES = {
    '完成', '结束', '末句', '此句为末', '完', '以上', '终', '已尽述', '止', '已述',
    '无后续', '无附加', '收束完毕', '已收束', '陈述完毕', '终了', '至此为止',
    '此条目最终版', '到此结束', '文止', '结束语止', '已至末尾', '无内容', '全条完',
    '末', '已终结', '不再继续', '该条到此终止', '描述结束', '完毕', '最后一次收束',
    '此后不再陈述本条', '结束陈述', '文字终止', '至此完成', '已完成', '终止本条',
    '以上为本条全部', '不再增补', '完成本条目描述', '该条正文结束', '停止扩写',
    '此条内容以本句为界', '以下无内容', '不再补充', '终止', '已述毕', '不复再写',
    '不再重复', '本条不再重复叙述', '该条已完整表述', '收束', '到此为止', '不延伸',
    '不再展开', '该字段到此为止', '不复述', '此条不追加', '本字段内容以本句终止',
    '该条目到此为止', '本条陈述到此为止',
}
SENTENCE_PUNCTUATION = '。！？!?；;.'
TRAILING_PUNCTUATION = ' \t\r\n。.!！?？；;，,、:：「」『』“”"\'()（）[]【】'


class RetentionInvariantError(ValueError):
    def __init__(self, problems):
        self.problems = problems
        super().__init__('Chair projection violated retention invariants: '
                         + '; '.join(row['path'] + ': ' + row['reason'] for row in problems))


def _sha256(value):
    wire = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(wire.encode('utf-8')).hexdigest()


def _location(path):
    return '/'.join(map(str, path))


def _ledger_entry(operation, path, source, reason, equivalent, original, retained_at, **extra):
    return {
        'operation': operation,
        'original_field': _location(path),
        'source': deepcopy(source),
        'reason': reason,
        'equivalent_information': deepcopy(equivalent),
        'original_sha256': _sha256(original),
        'retained_at': retained_at,
        **extra,
    }


def _reference_only_episode(value):
    return isinstance(value, dict) and not set(value) - REFERENCE_FIELDS


def _paragraphs(text):
    if not isinstance(text, str) or not text:
        return []
    return [row for row in re.split(r'\r?\n[ \t]*\r?\n(?:[ \t]*\r?\n)*', text) if row.strip()]


def _sentences(text):
    rows = []
    start = 0
    index = 0
    while index < len(text):
        if text[index] in SENTENCE_PUNCTUATION or text[index] in '\r\n':
            end = index + 1
            while end < len(text) and text[end] in SENTENCE_PUNCTUATION:
                end += 1
            while end < len(text) and text[end] in ' \t\r\n':
                end += 1
            rows.append((start, end, text[start:end]))
            start = end
            index = end
        else:
            index += 1
    if start < len(text):
        rows.append((start, len(text), text[start:]))
    return rows


def _pure_closure(sentence):
    normalized = unicodedata.normalize('NFKC', sentence).strip(TRAILING_PUNCTUATION).casefold()
    return normalized in CLOSURE_PHRASES


def trim_closure_suffix(text):
    """Remove only a terminal run of at least three exact, non-clinical closure phrases."""
    if not isinstance(text, str):
        return text, None
    sentences = _sentences(text)
    last = len(sentences)
    while last and not unicodedata.normalize('NFKC', sentences[last - 1][2]).strip(TRAILING_PUNCTUATION):
        last -= 1
    first = last
    while first and _pure_closure(sentences[first - 1][2]):
        first -= 1
    count = last - first
    if count < 3 or first == 0 or not text[:sentences[first][0]].strip():
        return text, None
    start = sentences[first][0]
    removed = text[start:]
    trimmed = text[:start].rstrip()
    return trimmed, {
        'removed_text': removed,
        'removed_sentences': count,
        'removed_sha256': _sha256(removed),
        'original_length': len(text),
        'retained_length': len(trimmed),
    }


def _trim_narrative_field(text, path):
    if path and path[-1] in {'statement', 'claim'} and isinstance(text, str) and len(text) >= 240:
        return trim_closure_suffix(text)
    return text, None


def _trim_narratives(node, path, role, source, ledger):
    if isinstance(node, dict):
        local_source = node.get('source_id', source)
        for key, value in list(node.items()):
            node[key] = _trim_narratives(value, (*path, key), role, local_source, ledger)
        return node
    if isinstance(node, list):
        for index, value in enumerate(node):
            node[index] = _trim_narratives(value, (*path, index), role, source, ledger)
        return node
    if isinstance(node, str):
        trimmed, removed = _trim_narrative_field(node, path)
        if removed is not None:
            ledger.append(_ledger_entry(
                'trim', path, {'role': role, 'source_id': source}, 'pure_closure_suffix',
                'Only terminal non-clinical closure phrases were removed; the clinical prefix is unchanged.',
                node, _location(path), **removed,
            ))
        return trimmed
    return node


def _deduplicate_evidence(projected, ledger):
    seen = {}
    seen_evidence = {}
    for evidence_index, evidence in enumerate(projected.get('evidence', [])):
        if not isinstance(evidence, dict):
            continue
        original_excerpt = evidence.get('excerpt')
        paragraphs = _paragraphs(original_excerpt)
        retained = []
        metadata = []
        equivalent_ids = set()
        for paragraph_index, paragraph in enumerate(paragraphs):
            path = ('evidence', evidence_index, 'excerpt', 'paragraphs', paragraph_index)
            source = {'evidence_id': evidence.get('id'), 'locator': evidence.get('locator')}
            duplicate = paragraph in seen
            if duplicate:
                retained_at = seen[paragraph]
                equivalent_ids.add(seen_evidence[paragraph])
            else:
                retained_at = _location(path)
                seen[paragraph] = retained_at
                seen_evidence[paragraph] = evidence.get('id')
                retained.append(paragraph)
            occurrence = {**source, 'original_field': _location(path)}
            metadata.append({
                'paragraph_sha256': _sha256(paragraph),
                'retained_at': retained_at,
                'duplicate': duplicate,
                'occurrences': [occurrence],
            })
            if duplicate:
                ledger.append(_ledger_entry(
                    'deduplicate', path, source, 'exact_duplicate_evidence_paragraph',
                    {'identical_paragraph_retained_at': retained_at}, paragraph, retained_at,
                ))
        if isinstance(original_excerpt, str):
            evidence['excerpt'] = '\n\n'.join(retained)
            evidence['dedup'] = {
                'original_paragraph_count': len(paragraphs),
                'retained_paragraph_count': len(retained),
                'deduplicated_paragraph_count': len(paragraphs) - len(retained),
                'paragraphs': metadata,
            }
            if equivalent_ids:
                evidence['equivalent_excerpt_refs'] = sorted(equivalent_ids)


def _filter_episodes(opinion, opinion_path, role, ledger):
    details = opinion.get('specialty_details')
    if not isinstance(details, dict) or not isinstance(details.get('episodes'), list):
        return
    episodes = details['episodes']
    retained = []
    for index, episode in enumerate(episodes):
        path = (*opinion_path, 'specialty_details', 'episodes', index)
        if _reference_only_episode(episode):
            source = {'role': role, 'source_id': episode.get('source_id')}
            equivalent = {
                'patient_spans': deepcopy(episode.get('p_refs', [])),
                'note': 'The shell has no episode-specific clinical field; referenced patient facts remain unchanged.',
            }
            ledger.append(_ledger_entry('drop', path, source, 'reference_only_episode',
                                        equivalent, episode, None))
        else:
            retained.append(episode)
    details['episodes'] = retained


def _judgment_specs(upstream):
    specs = []
    for run_index, run in enumerate(upstream):
        if not isinstance(run, dict) or run.get('execution_status') != 'completed':
            continue
        opinion = run.get('opinion')
        role = run.get('role')
        if not isinstance(opinion, dict):
            continue
        candidates = [('assessment', opinion.get('assessment'), ('opinion', 'assessment')),
                      ('proposed_actions', opinion.get('proposed_actions'),
                       ('opinion', 'proposed_actions')),
                      ('decision_gaps', opinion.get('decision_gaps'), ('opinion', 'decision_gaps'))]
        details = opinion.get('specialty_details')
        if isinstance(details, dict):
            for field in sorted(JUDGMENT_FIELDS.get(role, set())):
                candidates.append((f'specialty_details.{field}', details.get(field),
                                   ('opinion', 'specialty_details', field)))
        for field, value, suffix in candidates:
            if value is None:
                continue
            rows = value if isinstance(value, list) else [value]
            for index, item in enumerate(rows):
                item_suffix = (*suffix, index) if isinstance(value, list) else suffix
                source_id = item.get('source_id') if isinstance(item, dict) else None
                specs.append({
                    'role': role,
                    'field': field,
                    'source_id': source_id,
                    'path': ['upstream_opinions', run_index, *item_suffix],
                })
    return specs


def _register_judgments(projected):
    judgments = []
    for index, spec in enumerate(_judgment_specs(projected.get('upstream_opinions', [])), 1):
        judgments.append({'id': f'J{index:03d}', **deepcopy(spec)})
    projected['independent_judgments'] = judgments


def project_chair_context(revised_context, *, verify=True):
    """Return a deep-copied model view, its retention ledger, and invariant results."""
    if not isinstance(revised_context, dict):
        raise TypeError('revised_context must be a JSON object')
    original = deepcopy(revised_context)
    projected = deepcopy(revised_context)
    ledger = []
    for field, value in original.items():
        if field not in HANDLED_TOP_LEVEL:
            ledger.append(_ledger_entry(
                'retain', (field,), field, 'unclassified_default_retained',
                'Exact deep copy; no lossy classification was applied.', value, field,
            ))
    for run_index, run in enumerate(projected.get('upstream_opinions', [])):
        if not isinstance(run, dict):
            continue
        role = run.get('role')
        opinion = run.get('opinion')
        if not isinstance(opinion, dict):
            continue
        run['opinion'] = _trim_narratives(
            opinion, ('upstream_opinions', run_index, 'opinion'), role, run.get('source_id'), ledger,
        )
        _filter_episodes(run['opinion'], ('upstream_opinions', run_index, 'opinion'), role, ledger)
    _deduplicate_evidence(projected, ledger)
    _register_judgments(projected)
    problems = validate_retention_invariants(original, projected, ledger)
    if verify and problems:
        raise RetentionInvariantError(problems)
    model_context = deepcopy(projected)
    for evidence in model_context.get('evidence', []):
        if isinstance(evidence, dict):
            evidence.pop('dedup', None)
    model_context['independent_judgments'] = [
        {'judgment_key': row['id'], 'source_ref': row['source_id'], 'role': row['role']}
        for row in projected['independent_judgments']
    ]
    return {
        'context': model_context,
        'audit_context': projected,
        'judgment_registry': projected['independent_judgments'],
        'retention_ledger': ledger,
        'retention_invariants': {'passed': not problems, 'problems': problems},
    }


def label_chair_judgments(payload, registry):
    """Attach decision pointers to their clinical objects in either visible input view."""
    result = {**payload, 'upstream_opinions': deepcopy(payload['upstream_opinions'])}
    result['independent_judgments'] = []
    for row in registry:
        target = result
        for step in row['path']:
            target = target[step]
        if target.get('source_id') != row['source_id'] or 'judgment_key' in target:
            raise ValueError('Chair judgment does not match its original specialist item')
        target['judgment_key'] = row['id']
        result['independent_judgments'].append({'judgment_key': row['id'], 'role': row['role']})
    return result


def _problem(path, code, reason):
    return {'path': _location(path), 'code': code, 'reason': reason}


def _compare_upstream(original, projected, path, problems):
    if isinstance(original, dict):
        if not isinstance(projected, dict) or set(original) != set(projected):
            problems.append(_problem(path, 'upstream_structure_changed',
                                     'Projection may not add or remove unclassified specialist fields.'))
            return
        for key in original:
            _compare_upstream(original[key], projected[key], (*path, key), problems)
        return
    if isinstance(original, list):
        if not isinstance(projected, list) or len(original) != len(projected):
            problems.append(_problem(path, 'upstream_list_changed',
                                     'Only reference-only episodes may be removed from specialist input.'))
            return
        for index, (before, after) in enumerate(zip(original, projected)):
            _compare_upstream(before, after, (*path, index), problems)
        return
    if isinstance(original, str):
        trimmed, removed = _trim_narrative_field(original, path)
        if projected != original and (removed is None or projected != trimmed):
            problems.append(_problem(path, 'unapproved_text_loss',
                                     'Narrative changes must be a validated terminal closure-suffix trim.'))
        return
    if projected != original:
        problems.append(_problem(path, 'upstream_value_changed', 'Unclassified specialist values must be retained.'))


def _validate_episodes(original, projected, problems):
    projected_runs = projected.get('upstream_opinions', [])
    for run_index, run in enumerate(original.get('upstream_opinions', [])):
        if run_index >= len(projected_runs):
            return
        before = run.get('opinion') if isinstance(run, dict) else None
        after = projected_runs[run_index].get('opinion') if isinstance(projected_runs[run_index], dict) else None
        if not isinstance(before, dict) or not isinstance(after, dict):
            continue
        before_details = before.get('specialty_details')
        after_details = after.get('specialty_details')
        if not isinstance(before_details, dict) or not isinstance(after_details, dict):
            continue
        episodes = before_details.get('episodes')
        retained = after_details.get('episodes')
        if not isinstance(episodes, list) or not isinstance(retained, list):
            continue
        expected = [row for row in episodes if not _reference_only_episode(row)]
        if len(retained) != len(expected):
            problems.append(_problem(('upstream_opinions', run_index, 'opinion', 'specialty_details', 'episodes'),
                                     'episode_retention_failed', 'Every non-reference-only episode must remain.'))
            continue
        for index, (before_row, after_row) in enumerate(zip(expected, retained)):
            path = ('upstream_opinions', run_index, 'opinion', 'specialty_details', 'episodes', index)
            _compare_upstream(before_row, after_row, path, problems)


def _validate_evidence(original, projected, problems):
    before = original.get('evidence', [])
    after = projected.get('evidence', [])
    if not isinstance(before, list) or not isinstance(after, list) or len(before) != len(after):
        problems.append(_problem(('evidence',), 'evidence_registry_changed', 'Every original evidence record must remain.'))
        return
    retained_paragraphs = []
    for index, (source, target) in enumerate(zip(before, after)):
        path = ('evidence', index)
        if not isinstance(source, dict) or not isinstance(target, dict):
            if source != target:
                problems.append(_problem(path, 'evidence_record_changed', 'Evidence records must remain aligned.'))
            continue
        for key in set(source) - {'excerpt'}:
            if source[key] != target.get(key):
                problems.append(_problem((*path, key), 'evidence_metadata_changed',
                                         'Evidence IDs, locators, and source metadata must be unchanged.'))
        if 'excerpt' in source:
            retained_paragraphs.extend(_paragraphs(target.get('excerpt')))
    original_paragraphs = [p for row in before if isinstance(row, dict) for p in _paragraphs(row.get('excerpt'))]
    for paragraph in set(original_paragraphs):
        if retained_paragraphs.count(paragraph) != 1:
            problems.append(_problem(('evidence',), 'evidence_paragraph_retention_failed',
                                     'Each exact source paragraph must occur exactly once in the projected excerpts.'))
    if any(p not in original_paragraphs for p in retained_paragraphs):
        problems.append(_problem(('evidence',), 'evidence_paragraph_invented',
                                 'Projected evidence paragraphs must come from the original excerpts.'))


def validate_retention_invariants(original, projected, ledger=None):
    """Return every detected loss or unapproved transformation; an empty list means retained."""
    problems = []
    if not isinstance(original, dict) or not isinstance(projected, dict):
        return [_problem((), 'invalid_context_type', 'Both retention snapshots must be JSON objects.')]
    for field, value in original.items():
        if field not in HANDLED_TOP_LEVEL and projected.get(field) != value:
            problems.append(_problem((field,), 'unclassified_field_changed',
                                     'Unclassified top-level fields default to exact retention.'))
    _validate_evidence(original, projected, problems)
    before_runs = original.get('upstream_opinions', [])
    after_runs = projected.get('upstream_opinions', [])
    if not isinstance(before_runs, list) or not isinstance(after_runs, list) or len(before_runs) != len(after_runs):
        problems.append(_problem(('upstream_opinions',), 'specialist_registry_changed',
                                 'Completed and failed specialist records must remain aligned.'))
    else:
        for index, (before, after) in enumerate(zip(before_runs, after_runs)):
            path = ('upstream_opinions', index)
            if not isinstance(before, dict) or not isinstance(after, dict):
                if before != after:
                    problems.append(_problem(path, 'specialist_record_changed', 'Specialist records must remain aligned.'))
                continue
            for key in set(before) - {'opinion'}:
                if before[key] != after.get(key):
                    problems.append(_problem((*path, key), 'specialist_status_changed',
                                             'Role, execution status, and absence metadata must be unchanged.'))
            before_opinion = before.get('opinion')
            after_opinion = after.get('opinion')
            if isinstance(before_opinion, dict) and isinstance(after_opinion, dict):
                before_details = before_opinion.get('specialty_details')
                if isinstance(before_details, dict) and 'episodes' in before_details:
                    before_opinion = deepcopy(before_opinion)
                    after_opinion = deepcopy(after_opinion)
                    expected = [row for row in before_details['episodes'] if not _reference_only_episode(row)]
                    before_opinion['specialty_details']['episodes'] = expected
                _compare_upstream(before_opinion, after_opinion, (*path, 'opinion'), problems)
            elif before_opinion != after_opinion:
                problems.append(_problem((*path, 'opinion'), 'missing_opinion_changed',
                                         'A failed role has no opinion and must not acquire one.'))
        _validate_episodes(original, projected, problems)
    expected_judgments = _judgment_specs(before_runs) if isinstance(before_runs, list) else []
    actual_judgments = projected.get('independent_judgments')
    if not isinstance(actual_judgments, list):
        problems.append(_problem(('independent_judgments',), 'judgment_registry_missing',
                                 'The independent judgment registry is required.'))
    else:
        actual_specs = [{key: row.get(key) for key in ('role', 'field', 'source_id', 'path')}
                        for row in actual_judgments if isinstance(row, dict)]
        if actual_specs != expected_judgments:
            problems.append(_problem(('independent_judgments',), 'judgment_registry_changed',
                                     'Only completed independent assessment, action, and listed specialty judgments may register.'))
        expected_ids = [f'J{index:03d}' for index in range(1, len(actual_judgments) + 1)]
        if [row.get('id') if isinstance(row, dict) else None for row in actual_judgments] != expected_ids:
            problems.append(_problem(('independent_judgments',), 'judgment_identity_invalid',
                                     'Judgment IDs must be sequential J001... identifiers.'))
        for index, row in enumerate(actual_judgments):
            if not isinstance(row, dict) or not isinstance(row.get('path'), list):
                problems.append(_problem(('independent_judgments', index), 'judgment_registry_changed',
                                         'Every judgment must resolve through its original snapshot path.'))
                continue
            target = projected
            try:
                for part in row['path']:
                    target = target[part]
            except (KeyError, IndexError, TypeError):
                problems.append(_problem(('independent_judgments', index), 'judgment_registry_changed',
                                         'The judgment source is absent from the projected specialist opinion.'))
                continue
            source_id = target.get('source_id') if isinstance(target, dict) else None
            if source_id != row.get('source_id'):
                problems.append(_problem(('independent_judgments', index), 'judgment_registry_changed',
                                         'The judgment source ID does not match its retained source object.'))
    if ledger is not None:
        for index, entry in enumerate(ledger):
            if not isinstance(entry, dict):
                problems.append(_problem(('retention_ledger', index), 'ledger_entry_invalid',
                                         'Every retention operation needs a structured entry.'))
                continue
            required = {'original_field', 'source', 'reason', 'equivalent_information',
                        'original_sha256', 'retained_at'}
            if required - set(entry):
                problems.append(_problem(('retention_ledger', index), 'ledger_entry_incomplete',
                                         'Ledger entries need source, reason, equivalent information, hash, and location.'))
    return problems


project_revised_context = project_chair_context
