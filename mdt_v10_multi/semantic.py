"""Conservative semantic acceptance checks layered above structural validation."""
from __future__ import annotations

from collections import Counter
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
INCOMPLETE_PROCEDURE = re.compile(
    r'(?:立体定向|(?:左|右|双)(?:侧|[额顶颞枕]叶)(?:病灶)?|'
    r'(?:开颅)?(?:手术|肿瘤|病灶)?切|(?:a )?series of)'
)
PENDING_IDENTITY = re.compile(r'(?:待定|待补|待补充|待核实|不详|未明确)$')
EPISODE_CLAUSE = re.compile(r'[。；;！!？?\n]|\.(?=\s|$)')
EPISODE_DATE = r'\d{4}(?:[-./]\d{1,2}(?:[-./]\d{1,2})?|年\d{1,2}月(?:\d{1,2}日)?)(?!\d)'
DATED_EPISODE_BOUNDARY = re.compile(rf',\s*(?=(?:随后)?(?:于)?\s*{EPISODE_DATE})')
EPISODE_DATE_END = re.compile(rf'{EPISODE_DATE}\s*$')
REPORTED_DOSE = r'\d+(?:\.\d+)?\s*(?:mg|mcg|[μµu]g|g|ml|iu|u|毫克|微克|克|毫升)(?![a-z])'
REGIMEN_ADMINISTRATION = re.compile(
    rf'^{REPORTED_DOSE}(?:\s*(?:ivgtt|iv|po|im|sc|静脉滴注|静滴|口服)(?![a-z]))?'
    r'(?:\s*d(?:\s*\d+(?:\s*[-–]\s*d?\s*\d+)?|(?=\s*\+)))?\s*(?:\+(?=\+$))?')
REGIMEN_LINK = re.compile(r'\+|联合(?:使用)?|合用|联用|plus|(?:was |were )?(?:combined with|co-administered with)|in combination with')
REGIMEN_LIST_SEPARATOR = re.compile(r',|、|和|与|及|and')
REGIMEN_LIST_END = re.compile(r'\s*(?:联合(?:使用|给药|治疗|方案)|联用|合用|(?:were |was )?(?:administered|given) together\b)')
SEPARATE_COURSES = re.compile(r'先后|改用|另行|\b(?:instead|followed by|separate courses?)\b')
HELD_REGIMEN_PREFIX = re.compile(r'(?<!未)(?:暂缓|暂停)(?:使用|服用|给药|联合)?\s*$')
EPISODE_NON_ADMINISTRATION = re.compile(
    r'(?:未曾|尚未|从未|未实际|未|拟|计划|建议)(?:使用|服用|接受|给药|开始|启动|联合|合用|联用)|并非联合|'
    r'\b(?:never|not(?: yet)?) (?:used|taken|given|administered|started|received|combined)\b|'
    r'\b(?:proposed|planned) (?:use|treatment|regimen|only|but (?:deferred|withheld))\b')
UNRECORDED_EPISODE_VALUE = re.compile(r'(?:未记录|未记载|无记录|未记录的(?:用药|药物)|not (?:recorded|documented))(?:[(:].*)?')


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
    if not identified_name(name) or name in {'未知药物', '未知操作'} or PENDING_IDENTITY.search(name):
        _issue(findings, 'REJECT', path, 'placeholder_content', 'Supply the full identity for this field.')
    elif any(name.count(left) != name.count(right) for left, right in ('()', '[]', '{}')):
        _issue(findings, 'REJECT', path, 'incomplete_fragment', 'The name has an unmatched delimiter.')
    elif procedure and INCOMPLETE_PROCEDURE.fullmatch(name):
        _issue(findings, 'REJECT', path, 'incomplete_procedure_name',
               'Supply the operation name in addition to its technique or anatomical qualifier.')
    elif not procedure and name not in medications and any(
        label.startswith(name) or label.endswith(name) for label in medications
    ):
        _issue(findings, 'REJECT', path, 'truncated_medication_name',
               'The name is only a fragment of a medication identity in the cited original record.')


def action_identity_findings(action, *, schema_fields=('procedure', 'components', 'name'), medications=(), path=()):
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


def _reported_component_pattern(name):
    # Parentheses can include a reported alias and another descriptor in the source.
    base, _, alias = name.partition('(')
    if not base.strip() or alias and not alias.endswith(')'):
        return re.compile(r'(?<![a-z0-9])' + re.escape(name) + r'(?![a-z0-9])')
    base = base.rstrip()
    # A Chinese drug name can abut a documented dose or course count.
    suffix = (r'(?![a-z0-9])' if base[-1].isascii()
              else rf'(?:(?![a-z0-9])|(?={REPORTED_DOSE}|\d+\s*周期))')
    base = r'(?<![a-z0-9])' + re.escape(base) + suffix
    if alias:
        return re.compile(base + r'\s*\(\s*' + re.escape(alias[:-1].strip()) + r'\s*(?:,[^()]*)?\)')
    return re.compile(base + r'(?:\s*\([^()]*\))?')


def _records_combination(clause, matches):
    occurrences = sorted((match.start(), match.end(), index)
                         for index, group in enumerate(matches) for match in group)
    size = len(matches)
    for i in range(len(occurrences) - size + 1):
        adjacent = occurrences[i:i + size]
        if len({row[2] for row in adjacent}) != size:
            continue
        end = adjacent[-1][1]
        if SEPARATE_COURSES.search(clause[:end] + clause[end:].partition(',')[0]):
            continue
        links = [REGIMEN_ADMINISTRATION.sub('', clause[left[1]:right[0]].strip())
                 for left, right in zip(adjacent, adjacent[1:])]
        if (all(REGIMEN_LINK.fullmatch(link) for link in links)
                or all(REGIMEN_LIST_SEPARATOR.fullmatch(link) for link in links)
                and REGIMEN_LIST_END.match(clause, adjacent[-1][1])):
            return True
    return False


def _episode_clauses(source):
    for text in EPISODE_CLAUSE.split(source):
        clause, *following = DATED_EPISODE_BOUNDARY.split(_normalized(text))
        for later in following:
            if EPISODE_DATE_END.search(clause):
                # A list of dates can belong to the same administration sentence.
                clause += ', ' + later
            else:
                yield clause
                clause = later
        yield clause


def _missing_episode_value(value):
    text = _normalized(value).rstrip('。.!?').strip()
    return not identified_name(text) or UNRECORDED_EPISODE_VALUE.fullmatch(text) is not None


def treatment_episode_problems(value, patient_spans, *, require_reported_line=False):
    """Require documented medication identities and explicitly linked regimens in the cited spans."""
    details = value.get('specialty_details')
    episodes = details.get('episodes') if isinstance(details, dict) else None
    if not isinstance(episodes, list):
        return
    sources = {span['id']: span['text'] for span in patient_spans if isinstance(span.get('text'), str)}
    for index, episode in enumerate(episodes):
        if not isinstance(episode, dict):
            continue
        path = ('specialty_details', 'episodes', index)
        # Preserve independent judgments, while an isolated course still blocks full handoff.
        scope = path if require_reported_line else None
        dates = episode.get('administration_dates_as_reported', [])
        dates = dates if isinstance(dates, list) else []
        refs = episode.get('p_refs')
        source_texts = [sources[ref] for ref in refs if isinstance(ref, str) and ref in sources] if isinstance(refs, list) else []
        line = episode.get('treatment_line')
        if isinstance(line, str) and (_missing_episode_value(line) or (
                require_reported_line and source_texts
                and not any(_normalized(line) in _normalized(source) for source in source_texts))):
            yield Problem((*path, 'treatment_line'),
                          'Quote the documented line for this course or return JSON null without quotes.',
                          str | None, isolate=scope, category='episode_source')
        stop_reason = episode.get('stop_reason')
        if isinstance(stop_reason, str) and _missing_episode_value(stop_reason):
            yield Problem((*path, 'stop_reason'),
                          'Quote the documented stop reason or return JSON null without quotes.',
                          str | None, isolate=scope, category='episode_source')
        date_problem = Problem((*path, 'administration_dates_as_reported'),
                               'Copy administration dates as written for this medication course. '
                               'Return [] when no documented dates can be kept.',
                               list[str], isolate=scope, category='episode_source')
        date_strings = [date for date in dates if isinstance(date, str)]
        reported_dates = [date for date in date_strings if not _missing_episode_value(date)]
        components = episode.get('components')
        valid_components = isinstance(components, list) and all(
            isinstance(row, dict) and isinstance(row.get('name'), str) for row in components)
        if require_reported_line and dates and not components:
            yield Problem(date_problem.path, 'This entry has no medication component. Return [] for '
                          'administration_dates_as_reported. Keep the separately sourced historical observations.',
                          list[str], isolate=scope, category='episode_source')
        elif reported_dates != date_strings and (not require_reported_line or not source_texts or not valid_components):
            yield date_problem
        if not components or not valid_components:
            continue  # The wire validator identifies missing or wrongly typed component fields.
        if any(_missing_episode_value(row['name']) for row in components):
            yield Problem(path, 'Use only identified, documented components. Put missing information in limitations or decision gaps.',
                          isolate=scope, category='episode_source')
            continue
        patterns = [_reported_component_pattern(_normalized(row['name'])) for row in components]
        if not source_texts:
            continue  # Request-local reference validation handles missing/invalid P.
        clauses = (clause for source in source_texts for clause in _episode_clauses(source))
        matched = [(clause, [[match for match in pattern.finditer(clause)
                              if not HELD_REGIMEN_PREFIX.search(clause[:match.start()])]
                             for pattern in patterns])
                   for clause in clauses if not EPISODE_NON_ADMINISTRATION.search(clause)]
        course_clauses = [clause for clause, groups in matched if all(groups)
                          and (len(patterns) == 1 or _records_combination(clause, groups))]
        if not all(any(groups[i] for _, groups in matched) for i in range(len(patterns))):
            yield Problem(path, 'Use medication names as documented in the cited passages that record the treatment course.',
                          isolate=scope, category='episode_source')
        elif not course_clauses:
            yield Problem(path, 'Group components only when a cited original passage explicitly records one combination regimen.',
                          isolate=scope, category='episode_source')
        elif require_reported_line and dates:
            supported_dates = [date for date in reported_dates if any(
                re.search(r'(?<!\d)(?<!\d[-./])' + re.escape(_normalized(date)) + r'(?!\d|[-./]\d)', clause)
                for clause in course_clauses)]
            if supported_dates != dates:
                supported = json.dumps(supported_dates, ensure_ascii=False)
                yield Problem(date_problem.path, f'Copy administration dates as written for this medication course. '
                              f'Of the submitted dates only {supported} are matched to this course. '
                              'Keep those dates and clear the unsupported values.',
                              list[str], isolate=scope, category='episode_source')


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
