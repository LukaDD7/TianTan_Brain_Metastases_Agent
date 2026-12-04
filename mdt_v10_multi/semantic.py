"""Conservative semantic acceptance checks layered above structural validation."""
from __future__ import annotations

from collections import Counter
import json
import re
import unicodedata

from pydantic import BaseModel

from .content import assess_content


SCALAR_NARRATIVE_FIELDS = {
    'action', 'rationale', 'statement', 'assessment', 'missing_information', 'why_it_matters',
    'how_to_obtain', 'decision_branch', 'responsible_specialty', 'no_action_reason',
    'coordination', 'difference',
}
LIST_NARRATIVE_FIELDS = {
    'prerequisites', 'risks', 'alternatives', 'pharmacy_conditions', 'conditions',
    'uncertainties', 'limitations',
}
REFERENCE_FIELDS = {
    'p_refs', 'e_refs', 'basis_refs', 'action_refs', 'action_ids', 'action_keys',
    'depends_on', 'related_judgment_keys',
}
DUPLICATE_ACTION_IGNORED = {
    'action_key', 'action_id', 'p_refs', 'e_refs', 'pharmacy_change', 'pharmacy_match',
    'pharmacy_review_status', 'prerequisites', 'risks', 'alternatives', 'pharmacy_conditions',
}


def _path(path):
    return '/'.join(map(str, path))


def _issue(findings, status, path, code, reason):
    row = {'status': status, 'path': _path(path), 'code': code, 'reason': reason}
    if row not in findings:
        findings.append(row)


def _content_code(status, reason):
    if status == 'needs_review':
        if 'English token' in reason:
            return 'short_english_expression'
        if 'short clinical' in reason:
            return 'short_clinical_expression'
        return 'short_chinese_expression'
    if 'blank' in reason or 'punctuation' in reason:
        return 'blank_content'
    if 'placeholder' in reason:
        return 'placeholder_content'
    if 'repetition loop' in reason:
        return 'repetition_loop'
    if 'isolated Chinese character' in reason:
        return 'single_character_content'
    if 'incomplete fragment' in reason:
        return 'incomplete_fragment'
    if 'number or symbol' in reason:
        return 'non_narrative_content'
    return 'non_string_content'


def _check_content(findings, path, value, *, review_short=True, review_english=True):
    status, reason = assess_content(
        value, review_short_chinese=review_short, review_single_english=review_english,
    )
    if status == 'adequate':
        return
    outcome = 'REJECT' if status == 'degenerate' else 'WARNING'
    _issue(findings, outcome, path, _content_code(status, reason), reason)


def _short_fact(path, field):
    return field == 'statement' and bool(path) and path[0] in {
        'current_status', 'timeline', 'patient_findings',
    }


def _content_walk(node, path, findings):
    if isinstance(node, BaseModel):
        node = node.model_dump(mode='json')
    if isinstance(node, dict):
        for field, value in node.items():
            item_path = (*path, field)
            if field in SCALAR_NARRATIVE_FIELDS and value is not None:
                short_fact = _short_fact(path, field)
                specialty = field == 'responsible_specialty'
                _check_content(
                    findings, item_path, value,
                    review_short=not short_fact and not specialty,
                    review_english=not short_fact and not specialty,
                )
            elif field in LIST_NARRATIVE_FIELDS and isinstance(value, list):
                seen = set()
                for index, item in enumerate(value):
                    marker = item if isinstance(item, str) else json.dumps(item, sort_keys=True, default=str)
                    if marker in seen or len(seen) >= 64:
                        continue
                    seen.add(marker)
                    _check_content(findings, (*item_path, index), item)
            _content_walk(value, item_path, findings)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _content_walk(value, (*path, index), findings)


def _schema_vocabulary(schema):
    result = set()

    def visit(node):
        if isinstance(node, dict):
            properties = node.get('properties')
            if isinstance(properties, dict):
                result.update(properties)
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    if isinstance(schema, dict):
        visit(schema)
    return result


def _array_checks(node, path, findings, schema_fields):
    if isinstance(node, BaseModel):
        node = node.model_dump(mode='json')
    if isinstance(node, dict):
        local_fields = schema_fields | set(node)
        for field, value in node.items():
            item_path = (*path, field)
            if isinstance(value, list):
                size = len(value)
                if size > 512 or size > 128 and field in LIST_NARRATIVE_FIELDS:
                    _issue(findings, 'REJECT', item_path, 'array_expansion',
                           f'Array has {size} items, consistent with uncontrolled output expansion.')
                elif size > 64:
                    _issue(findings, 'WARNING', item_path, 'large_array',
                           f'Array has {size} items and needs review for task relevance.')
                strings = [row for row in value if isinstance(row, str)]
                counts = Counter(strings)
                if field in REFERENCE_FIELDS and size >= 32 and counts:
                    repeated = sum(count - 1 for count in counts.values())
                    most_common = max(counts.values())
                    if most_common >= 16 or most_common >= 8 and repeated / size >= 0.5:
                        _issue(findings, 'REJECT', item_path, 'extreme_reference_repetition',
                               f'Reference array has {size} items but only {len(counts)} distinct values.')
                elif field not in REFERENCE_FIELDS and len(strings) == size and counts:
                    most_common = max(counts.values())
                    if most_common >= 3:
                        _issue(findings, 'REJECT', item_path, 'repeated_string_items',
                               f'Exact string items repeat up to {most_common} times in this array.')
                    elif most_common == 2:
                        _issue(findings, 'WARNING', item_path, 'duplicate_string_items',
                               'An exact string item occurs more than once in this array.')
                field_tokens = [row for row in strings if row in local_fields]
                if len(set(field_tokens)) >= 3 and len(field_tokens) >= 3:
                    _issue(findings, 'REJECT', item_path, 'schema_field_name_loop',
                           'Narrative array repeatedly contains Schema or sibling field names instead of clinical content.')
            _array_checks(value, item_path, findings, schema_fields)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _array_checks(value, (*path, index), findings, schema_fields)


def _normalized(value):
    if isinstance(value, str):
        return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', value)).strip().casefold()
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)


def _duplicate_actions(value, findings):
    actions = value.get('actions') if isinstance(value, dict) else None
    if not isinstance(actions, list):
        return
    seen = {}
    for index, action in enumerate(actions):
        if not isinstance(action, dict) or not isinstance(action.get('action'), str):
            continue
        signature = tuple(sorted(
            (field, _normalized(item)) for field, item in action.items()
            if field not in DUPLICATE_ACTION_IGNORED
        ))
        if signature in seen:
            _issue(findings, 'REJECT', ('actions', index), 'duplicate_action',
                   f'Action duplicates actions/{seen[signature]} without a distinct clinical proposal.')
        else:
            seen[signature] = index


def _action_keys(actions, findings):
    keys = {}
    for index, action in enumerate(actions):
        if not isinstance(action, dict):
            continue
        key = action.get('action_key') or action.get('action_id')
        if not isinstance(key, str) or not key:
            continue
        if key in keys:
            _issue(findings, 'REJECT', ('actions', index), 'duplicate_action_key',
                   f'Action reference {key!r} is already used by actions/{keys[key]}.')
        else:
            keys[key] = index
    return keys


def _dependency_checks(value, findings):
    if not isinstance(value, dict):
        return
    actions = value.get('actions')
    if not isinstance(actions, list):
        return
    keys = _action_keys(actions, findings)
    if not actions and value.get('no_action_reason') is None:
        _issue(findings, 'REJECT', ('no_action_reason',), 'missing_decision',
               'Empty actions require a substantive no_action_reason.')
    if actions and value.get('no_action_reason') is not None:
        _issue(findings, 'REJECT', ('no_action_reason',), 'conflicting_no_action_reason',
               'no_action_reason must be null when actions are present.')

    graph = {key: {} for key in keys}

    def refs(row, path, *, required=False):
        present = [field for field in ('action_refs', 'action_ids', 'action_keys') if field in row]
        if not present:
            if required:
                _issue(findings, 'REJECT', path, 'missing_action_reference',
                       'This coordination row must reference at least one existing action.')
            return []
        selected = row[present[0]]
        if not isinstance(selected, list) or required and not selected:
            _issue(findings, 'REJECT', (*path, present[0]), 'missing_action_reference',
                   'This coordination row must reference at least one existing action.')
            return []
        valid_strings = [key for key in selected if isinstance(key, str)]
        if len(valid_strings) != len(selected):
            _issue(findings, 'REJECT', (*path, present[0]), 'invalid_action_reference',
                   'Every action dependency must be a request-local string reference.')
        duplicates = [key for key, count in Counter(valid_strings).items() if count > 1]
        if duplicates:
            _issue(findings, 'REJECT', (*path, present[0]), 'duplicate_action_reference',
                   'A coordination row must not repeat the same action dependency.')
        unknown = sorted({key for key in valid_strings if key not in keys})
        if unknown:
            _issue(findings, 'REJECT', (*path, present[0]), 'unknown_action_reference',
                   'Unknown action references: ' + ', '.join(unknown))
        return valid_strings

    for section in ('sequence', 'decision_gaps', 'unresolved_issues'):
        rows = value.get(section)
        if not isinstance(rows, list):
            continue
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            path = (section, index)
            targets = refs(row, path, required=section == 'sequence')
            dependencies = row.get('depends_on')
            if isinstance(dependencies, list):
                unknown = sorted({key for key in dependencies if isinstance(key, str) and key not in keys})
                if unknown:
                    _issue(findings, 'REJECT', (*path, 'depends_on'), 'unknown_action_reference',
                           'Unknown action dependencies: ' + ', '.join(unknown))
                for target in targets:
                    if target in graph:
                        for key in dependencies:
                            if isinstance(key, str) and key in keys:
                                graph[target][key] = (*path, 'depends_on')

    for index, action in enumerate(actions):
        if not isinstance(action, dict) or not isinstance(action.get('depends_on'), list):
            continue
        key = action.get('action_key') or action.get('action_id')
        dependencies = action['depends_on']
        path = ('actions', index, 'depends_on')
        if any(not isinstance(row, str) for row in dependencies):
            _issue(findings, 'REJECT', path, 'invalid_action_reference',
                   'Every action dependency must be a request-local string reference.')
        valid = [row for row in dependencies if isinstance(row, str)]
        if len(valid) != len(set(valid)):
            _issue(findings, 'REJECT', path, 'duplicate_action_reference',
                   'An action must not repeat the same dependency.')
        if key in valid:
            _issue(findings, 'REJECT', path, 'self_dependency', 'An action cannot depend on itself.')
        unknown = sorted(set(valid) - keys.keys())
        if unknown:
            _issue(findings, 'REJECT', path, 'unknown_action_reference',
                   'Unknown action dependencies: ' + ', '.join(unknown))
        if isinstance(key, str) and key in graph:
            for dependency in valid:
                if dependency in keys and dependency != key:
                    graph[key][dependency] = path

    # DFS back edges identify dependency fields that can break each detected cycle.
    # The explicit stack keeps the diagnostics bounded by the graph size.
    visited = set()
    for root in graph:
        if root in visited:
            continue
        active = {root}
        stack = [(root, iter(graph[root].items()))]
        while stack:
            key, edges = stack[-1]
            edge = next(edges, None)
            if edge is None:
                stack.pop()
                active.remove(key)
                visited.add(key)
                continue
            dependency, path = edge
            if dependency in active:
                _issue(findings, 'REJECT', path, 'dependency_cycle',
                       f'Depending on {dependency!r} closes an action dependency cycle.')
            elif dependency not in visited:
                active.add(dependency)
                stack.append((dependency, iter(graph[dependency].items())))


def validate_semantics(value, *, schema=None):
    """Return PASS, WARNING, or REJECT without inferring clinical correctness."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode='json')
    findings = []
    if not isinstance(value, dict):
        _issue(findings, 'REJECT', (), 'invalid_candidate_type', 'Semantic validation requires a JSON object.')
    else:
        _content_walk(value, (), findings)
        _array_checks(value, (), findings, _schema_vocabulary(schema))
        _duplicate_actions(value, findings)
        _dependency_checks(value, findings)
    if any(row['status'] == 'REJECT' for row in findings):
        status = 'REJECT'
    elif findings:
        status = 'WARNING'
    else:
        status = 'PASS'
    return {
        'status': status,
        'findings': findings,
        'clinical_correctness': 'REQUIRES CLINICAL REVIEW',
    }


validate_semantic = validate_semantics
semantic_validation = validate_semantics
