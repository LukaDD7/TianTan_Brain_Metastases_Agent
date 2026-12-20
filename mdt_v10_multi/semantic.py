"""Conservative semantic acceptance checks layered above structural validation."""
from __future__ import annotations

from collections import Counter
from datetime import date
import json
import re
import unicodedata

from pydantic import BaseModel

from .content import assess_content
from .pharmacy import identified_name
from .validation import Problem


SCALAR_NARRATIVE_FIELDS = {
    'action', 'rationale', 'statement', 'assessment', 'missing_information', 'why_it_matters',
    'how_to_obtain', 'decision_branch', 'responsible_specialty', 'no_action_reason',
    'condition', 'coordination', 'difference',
}
LIST_NARRATIVE_FIELDS = {
    'prerequisites', 'risks', 'alternatives', 'pharmacy_conditions', 'conditions',
    'uncertainties', 'limitations',
}
REFERENCE_FIELDS = {
    'p_refs', 'e_refs', 'basis_refs', 'action_refs', 'action_ids', 'action_keys',
    'after', 'depends_on', 'related_judgment_keys',
}
DUPLICATE_ACTION_IGNORED = {
    'action_key', 'action_id', 'p_refs', 'e_refs', 'pharmacy_change', 'pharmacy_match',
    'pharmacy_review_status', 'prerequisites', 'risks', 'alternatives', 'pharmacy_conditions',
}
PENDING_MEDICATION = re.compile(r'(?:待定|待补|待补充|待核实|不详|未明确)$')
UNRECORDED_EPISODE_VALUE = re.compile(r'(?:未记录|未记载|无记录|未记录的(?:用药|药物)|not (?:recorded|documented))(?:[(:].*)?')
_HYPHENATED_DATE = re.compile(
    r'(?<![\da-zA-Z])(?<![\da-zA-Z][._/-])\d{4}-\d{1,2}-\d{1,2}'
    r'(?![\da-zA-Z]|[._/-][\da-zA-Z])')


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
    if 'number or symbol' in reason or 'serialized object or list' in reason:
        return 'non_narrative_content'
    return 'non_string_content'


def _check_content(findings, path, value, *, review_short=True, review_english=True, schema_fields=()):
    status, reason = assess_content(
        value, review_short_chinese=review_short, review_single_english=review_english,
    )
    if isinstance(value, str) and _normalized(value) in schema_fields:
        _issue(findings, 'REJECT', path, 'schema_field_name_content',
               'Supply clinical content in place of the Schema field name.')
        return
    if isinstance(value, str) and re.fullmatch(r'[a-z]', _normalized(value)):
        _issue(findings, 'REJECT', path, 'single_character_content',
               'One isolated letter does not complete this field.')
        return
    if status == 'adequate':
        return
    outcome = 'REJECT' if status == 'degenerate' else 'WARNING'
    _issue(findings, outcome, path, _content_code(status, reason), reason)


def _short_fact(path, field):
    return field == 'statement' and bool(path) and path[0] in {
        'current_status', 'timeline', 'patient_findings',
    }


def documented_medication_names(payload):
    """Use only names that can be located in the original spans cited by actual-use targets."""
    texts = {span['id']: _normalized(span['text']) for span in payload.get('patient_spans', [])
             if isinstance(span.get('text'), str)}
    names = set()
    for target in payload.get('pharmacy_targets', []):
        if target.get('kind') != 'actual_medication':
            continue
        excerpts = [texts[ref] for ref in target.get('p_refs', []) if ref in texts]
        for component in target.get('components', []):
            name = component.get('name')
            if not isinstance(name, str):
                continue
            for label in [_normalized(name), *re.split(r'[()]', _normalized(name))]:
                label = label.strip()
                if label and any(re.search(r'(?<![a-z0-9])' + re.escape(label) + r'(?![a-z0-9])', text)
                                 for text in excerpts):
                    names.add(label)
    return names


def _check_identity(findings, path, value, schema_fields, medications, *, procedure):
    _check_content(findings, path, value, review_short=False, review_english=False, schema_fields=schema_fields)
    if not isinstance(value, str) or any(row['path'] == _path(path) for row in findings):
        return
    name = _normalized(value).rstrip('。.!！?？').strip()
    if not identified_name(name) or name in {'未知药物', '未知操作'}:
        _issue(findings, 'REJECT', path, 'placeholder_content', 'Supply the identity for this field.')
    elif any(name.count(left) != name.count(right) for left, right in ('()', '[]', '{}')):
        _issue(findings, 'REJECT', path, 'incomplete_fragment', 'The name has an unmatched delimiter.')
    elif not procedure and medications is not None and PENDING_MEDICATION.search(name):
        _issue(findings, 'REJECT', path, 'placeholder_content', 'Supply the medication identity for this field.')
    elif not procedure and medications is not None and name not in medications and any(
        label.startswith(name) or label.endswith(name) for label in medications
    ):
        _issue(findings, 'REJECT', path, 'truncated_medication_name',
               'The name is only a fragment of a medication identity in the cited original record.')


def action_identity_findings(action, *, schema_fields=('procedure', 'components', 'name'), medications=None, path=()):
    findings = []
    if action.get('procedure') is not None:
        _check_identity(findings, (*path, 'procedure'), action['procedure'], schema_fields, medications, procedure=True)
    if isinstance(action.get('components'), list):
        for index, component in enumerate(action['components']):
            if isinstance(component, dict) and 'name' in component:
                _check_identity(findings, (*path, 'components', index, 'name'), component['name'],
                                schema_fields, medications, procedure=False)
    return findings


def _content_walk(node, path, findings, schema_fields, medications):
    if isinstance(node, BaseModel):
        node = node.model_dump(mode='json')
    if isinstance(node, dict):
        if len(path) == 2 and path[0] == 'actions' and isinstance(path[1], int):
            findings.extend(action_identity_findings(node, schema_fields=schema_fields, medications=medications, path=path))
        for field, value in node.items():
            item_path = (*path, field)
            if field in SCALAR_NARRATIVE_FIELDS and value is not None:
                short_fact = _short_fact(path, field)
                specialty = field == 'responsible_specialty'
                _check_content(
                    findings, item_path, value,
                    review_short=not short_fact and not specialty,
                    review_english=not short_fact and not specialty,
                    schema_fields=schema_fields,
                )
            elif field in LIST_NARRATIVE_FIELDS and isinstance(value, list):
                seen = set()
                for index, item in enumerate(value):
                    marker = item if isinstance(item, str) else json.dumps(item, sort_keys=True, default=str)
                    if marker in seen or len(seen) >= 64:
                        continue
                    seen.add(marker)
                    _check_content(findings, (*item_path, index), item, schema_fields=schema_fields)
            _content_walk(value, item_path, findings, schema_fields, medications)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _content_walk(value, (*path, index), findings, schema_fields, medications)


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


def _missing_episode_value(value):
    text = _normalized(value).rstrip('。.!?').strip()
    return not identified_name(text) or UNRECORDED_EPISODE_VALUE.fullmatch(text) is not None


def _date_in_source(value, sources):
    token = r'(?<![\d])(?<!\d[-./])' + re.escape(_normalized(value)) + r'(?!\d|[-./]\d)'
    return any(re.search(token, text) for text in sources)


def bind_episode_date_spellings(candidate, patient):
    """Restore cited date spelling for an unambiguous change in numeric padding."""
    details = candidate.get('specialty_details')
    episodes = details.get('episodes') if isinstance(details, dict) else None
    if not isinstance(episodes, list):
        return []
    field = 'administration_dates_as_reported'
    changes = []
    for index, episode in enumerate(episodes):
        if not isinstance(episode, dict):
            continue
        dates, refs, components = (episode.get(key) for key in (field, 'p_refs', 'components'))
        if not (isinstance(dates, list) and isinstance(refs, list) and isinstance(components, list) and components):
            continue
        # A date spelling is a formatting fact only when the episode points to
        # one source span. With multiple spans there is no deterministic way to
        # tell which course or event owns the same calendar date. Leave those
        # cases for the specialist's cited correction instead of inferring
        # treatment attribution from nearby text.
        if (len(refs) != 1 or any(not isinstance(ref, str) or ref not in patient for ref in refs)):
            continue
        cited = [patient[ref] for ref in refs]
        normalized_sources = [_normalized(text) for text in cited]
        for position, value in enumerate(dates):
            if not isinstance(value, str):
                continue
            parts = value.split('-')
            if (len(parts) != 3 or len(parts[0]) != 4 or not all(1 <= len(part) <= 2 for part in parts[1:])
                    or not all(part.isascii() and part.isdecimal() for part in parts)):
                continue
            try:
                day = date(*map(int, parts))
            except ValueError:
                continue
            if _date_in_source(value, normalized_sources):
                continue
            spellings = {f'{day.year:04d}-{month}-{number}'
                         for month in {str(day.month), f'{day.month:02d}'}
                         for number in {str(day.day), f'{day.day:02d}'}}
            # Normalize only the candidate's existing calendar date to a spelling
            # found in its one cited passage. This confirms date precision and text,
            # not ownership of the date by a particular drug or treatment episode.
            # Episode attribution remains the specialist's clinical judgment.
            matches = set()
            for text in cited:
                for match in _HYPHENATED_DATE.finditer(text):
                    if match.group(0) in spellings:
                        matches.add(match.group(0))
            if len(matches) == 1:
                actual, = matches
                changes.append((('specialty_details', 'episodes', index, field, position), actual))
    return changes


def treatment_episode_problems(value, patient_spans, *, focused=False):
    """Check fields used for source lookup. Clinical attribution belongs to the specialists and auditor."""
    details = value.get('specialty_details')
    episodes = details.get('episodes') if isinstance(details, dict) else None
    if not isinstance(episodes, list):
        return
    sources = {span['id']: _normalized(span['text']) for span in patient_spans
               if isinstance(span.get('text'), str)}
    for index, episode in enumerate(episodes):
        if not isinstance(episode, dict):
            continue
        path = ('specialty_details', 'episodes', index)
        scope = path if focused else None
        for field, label in (('treatment_line', 'line'), ('stop_reason', 'stop reason')):
            field_value = episode.get(field)
            if isinstance(field_value, str) and _missing_episode_value(field_value):
                yield Problem((*path, field), f'Use the documented {label} or JSON null.',
                              str | None, isolate=scope, category='episode_source')
        components = episode.get('components')
        if isinstance(components, list) and any(
                isinstance(row, dict) and isinstance(row.get('name'), str) and _missing_episode_value(row['name'])
                for row in components):
            yield Problem(path, 'Identify the administered components. Record unknown drugs in limitations or decision gaps.',
                          isolate=scope, category='episode_source')
        dates = episode.get('administration_dates_as_reported')
        if not isinstance(dates, list) or not dates:
            continue
        date_path = (*path, 'administration_dates_as_reported')
        if focused and not components:
            yield Problem(date_path, 'Administration dates require an identified medication component. '
                          'Record other dated observations separately.', list[str], isolate=scope,
                          category='episode_source')
            continue
        refs = episode.get('p_refs')
        source_texts = [sources[ref] for ref in refs if isinstance(ref, str) and ref in sources] if isinstance(refs, list) else []
        for reported in dates:
            if not isinstance(reported, str):
                continue  # The wire schema diagnoses wrongly typed entries.
            if _missing_episode_value(reported) or (focused and source_texts and not _date_in_source(reported, source_texts)):
                yield Problem(date_path, 'Copy the administration dates as written verbatim in the cited p_refs passages for this course. '
                              'Do not infer calendar dates from relative expressions (e.g., "昨日", "入院后") or uncited spans; '
                              'use [] if no literal date string appears in the cited passages.', list[str], isolate=scope,
                              category='episode_source')
                break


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
            if section == 'sequence' and row.get('directed') is True:
                linked = row.get('action_ids')
                if isinstance(linked, list) and len(linked) >= 2:
                    dependent, *prerequisites = linked
                    if isinstance(dependent, str) and dependent in graph:
                        for prerequisite in prerequisites:
                            if isinstance(prerequisite, str) and prerequisite in keys:
                                graph[dependent][prerequisite] = (*path, 'action_ids')

    for index, action in enumerate(actions):
        if not isinstance(action, dict):
            continue
        relation = action.get('dependency')
        if not isinstance(relation, dict):
            continue
        if (not relation.get('after') and relation.get('condition') is None
                and (relation.get('p_refs') or relation.get('e_refs'))):
            _issue(findings, 'REJECT', ('actions', index, 'dependency'), 'missing_dependency_meaning',
                   'Attach these sources to a preceding action or a clinical condition, or omit the empty relation.')
        if not isinstance(dependencies := relation.get('after'), list):
            continue
        key = action.get('action_key')
        path = ('actions', index, 'dependency', 'after')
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

    for dependency, path in dependency_back_edges(graph):
        _issue(findings, 'REJECT', path, 'dependency_cycle',
               f'Depending on {dependency!r} closes an action dependency cycle.')


def dependency_back_edges(graph, *, previous_edges=frozenset()):
    """Locate cycle edges, preferring a new dependency over a retained one."""
    visited = set()
    for root in graph:
        if root in visited:
            continue
        active = {root: 0}
        stack = [(root, iter(graph[root].items()))]
        path_edges = []
        while stack:
            key, edges = stack[-1]
            edge = next(edges, None)
            if edge is None:
                stack.pop()
                active.pop(key)
                visited.add(key)
                if stack:
                    path_edges.pop()
                continue
            dependency, path = edge
            if dependency in active:
                if (key, dependency) in previous_edges:
                    for source, target, new_path in reversed(path_edges[active[dependency]:]):
                        if (source, target) not in previous_edges:
                            dependency, path = target, new_path
                            break
                yield dependency, path
            elif dependency not in visited:
                active[dependency] = len(stack)
                stack.append((dependency, iter(graph[dependency].items())))
                path_edges.append((key, dependency, path))


def validate_semantics(value, *, schema=None, documented_medications=()):
    """Return PASS, WARNING, or REJECT without inferring clinical correctness."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode='json')
    findings = []
    if not isinstance(value, dict):
        _issue(findings, 'REJECT', (), 'invalid_candidate_type', 'Semantic validation requires a JSON object.')
    else:
        vocabulary = _schema_vocabulary(schema)
        _content_walk(value, (), findings, {_normalized(field) for field in vocabulary},
                      {_normalized(name) for name in documented_medications})
        _array_checks(value, (), findings, vocabulary)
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
