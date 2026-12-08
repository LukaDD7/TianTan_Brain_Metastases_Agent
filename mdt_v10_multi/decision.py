from __future__ import annotations

from pydantic import BaseModel

from mdt_v10.llm import OutputValidationError

from .chair_assembly import disputed_observation
from .fields import handoff_dump
from .models import EvidenceParameter, TreatmentEpisode
from .pharmacy import needs_pharmacy_review
from .validation import LocalError, Problem, action_reason_problem, dependent_edit_problem, disposition_problems


DRAFT_SECTIONS = (
    'current_status', 'timeline', 'actions', 'sequence', 'specialist_differences',
    'specialist_dispositions', 'decision_gaps', 'uncertainties',
)
CORRECTIVE_DISPOSITIONS = {'correct', 'decline'}


def episode_response_targets(specialists):
    for run in specialists:
        if run.record.role == 'primary_oncology' and run.opinion is not None:
            for index, episode in enumerate(run.opinion.specialty_details.episodes):
                path = f'specialists/primary_oncology/specialty_details/episodes/{index}/responses'
                yield from (f'{path}/{i}' for i in range(len(episode.responses)))


def specialist_targets(specialists, *, include_episode_responses=False):
    targets = []
    for run in specialists:
        prefix = f'specialists/{run.record.role}'
        targets.append(prefix)
        if not run.opinion:
            continue
        opinion = handoff_dump(run.opinion, exclude={'role', 'execution_status'})
        details = opinion.pop('specialty_details')
        for fields, base in ((opinion, prefix), (details, f'{prefix}/specialty_details')):
            for field, items in fields.items():
                if isinstance(items, list):
                    targets.extend(f'{base}/{field}/{index}' for index in range(len(items)))
                elif items is not None:
                    targets.append(f'{base}/{field}')

        def parameter_targets(value, path):
            if isinstance(value, EvidenceParameter):
                targets.append(path)
                return
            if isinstance(value, list):
                for index, item in enumerate(value):
                    parameter_targets(item, f'{path}/{index}')
            elif isinstance(value, BaseModel):
                for field in type(value).model_fields:
                    parameter_targets(getattr(value, field), f'{path}/{field}')

        parameter_targets(run.opinion, prefix)
    if include_episode_responses:
        # Preserve the identifiers of previously addressable specialist items.
        targets.extend(episode_response_targets(specialists))
    return targets


def specialist_object(run, path):
    value = run.opinion
    for part in path.split('/')[2:]:
        if value is None:
            return None
        value = value[int(part)] if isinstance(value, list) else getattr(value, part, None)
    return value


def audit_targets(draft, specialists):
    targets = ['report', 'no_action_reason']
    for field in DRAFT_SECTIONS:
        targets.append(field)
        targets.extend(f'{field}/{index}' for index in range(len(getattr(draft, field))))
    return [*targets, *specialist_targets(specialists, include_episode_responses=True)]


def corrective_targets(draft):
    return {item.target for item in draft.specialist_dispositions if item.disposition in CORRECTIVE_DISPOSITIONS}


def repeated_source_assertions(draft, specialists, *, include_episode_responses=True):
    """Locate whole assertions repeated in the effective decision after a correction."""
    observations = [*draft.current_status, *draft.timeline]
    statements = [row.statement for row in [*draft.sequence, *draft.specialist_differences]]
    statements.extend(row.statement for row in draft.specialist_dispositions
                      if row.disposition not in CORRECTIVE_DISPOSITIONS)
    statements.extend(draft.uncertainties)
    if draft.no_action_reason:
        statements.append(draft.no_action_reason)
    for gap in draft.decision_gaps:
        statements.extend((gap.missing_information, gap.why_it_matters, gap.how_to_obtain, gap.decision_branch))
    for action in draft.actions:
        statements.extend((action.action, action.rationale, *action.risks, *action.prerequisites,
                           *action.alternatives, *action.pharmacy_conditions))
        statements.extend(condition for parameter in action.parameters for condition in parameter.conditions)
    effective = {s.strip() for s in statements}
    all_effective = effective | {row.statement.strip() for row in observations}
    response_targets = set(episode_response_targets(specialists)) if include_episode_responses else set()
    response_prose = effective | {row.statement.strip() for row in [*draft.current_status, *draft.specialist_dispositions]}
    opinions = {run.record.role: run for run in specialists if run.opinion}
    repeated = set()
    for path in corrective_targets(draft):
        run = opinions.get(path.split('/')[1])
        item = specialist_object(run, path) if run is not None else None
        # Names, dates, action titles and shared pieces of a multi-field plan cannot
        # establish that a clinical assertion is still in use. A qualified
        # quotation differs from repeating the whole assertion verbatim.
        if path in response_targets or include_episode_responses and isinstance(item, TreatmentEpisode):
            responses = item.responses if isinstance(item, TreatmentEpisode) else [item]
            if any(row.statement.strip() in response_prose for row in responses) or any(
                    disputed_observation(row, responses, require_shared_source=False) for row in draft.timeline):
                repeated.add(path)
            continue
        assertion = getattr(item, 'statement', None) or getattr(item, 'claim', None)
        if assertion and assertion.strip() in all_effective:
            repeated.add(path)
    return repeated


def independent_judgment_targets(specialists):
    judgment_fields = {'assessment', 'proposed_actions', 'decision_gaps'}
    specialty_judgments = {
        'neurosurgery': {'procedure_goals', 'urgency', 'operative_conditions_and_risks'},
        'radiation': {'plans'},
        'oncology_pharmacy': {'checks', 'interactions', 'perioperative_conditions', 'monitoring'},
    }
    result = {}
    for run in specialists:
        if run.record.execution_status != 'completed' or run.opinion is None:
            continue
        for path in specialist_targets([run]):
            parts = path.split('/')
            if len(parts) < 3:
                continue
            if parts[2] in judgment_fields or (len(parts) > 3 and parts[2] == 'specialty_details'
                                               and parts[3] in specialty_judgments.get(parts[1], set())):
                result.setdefault(parts[1], set()).add(path)
    return result


def validate_dispositions(draft, specialists):
    active = {run.record.role for run in specialists if run.record.execution_status == 'completed' and run.opinion}
    allowed = {path for path in specialist_targets(specialists, include_episode_responses=True)
               if path.split('/')[1] in active}
    dispositions = [i.model_dump() for i in draft.specialist_dispositions]
    problems = list(disposition_problems([i.model_dump() for i in draft.specialist_differences],
                                         dispositions, active, allowed))
    targets = independent_judgment_targets(specialists)
    covered = {role for role, paths in targets.items()
               if any(item.target in paths for item in draft.specialist_dispositions)}
    missing = sorted(targets.keys() - covered)
    if missing:
        problems.append(Problem(('specialist_dispositions',),
                                'Address every visible independent specialty judgment with adopt, conditional adoption, '
                                'correction, decline with reason, or an explicit no-effect rationale. Missing specialties: '
                                + ', '.join(missing)))
    if problems:
        raise LocalError(*problems)


def revision_problems(initial, edits, problems):
    """Translate validation of the assembled draft back to positions in the submitted edits."""
    result = {}
    for issue in problems:
        field, *tail = issue.path
        if len(tail) < 2:
            result[issue.path] = issue
            continue
        changed = getattr(edits, field)
        original = list(range(len(getattr(initial, field))))
        withdrawn = {e.index for e in changed if e.replacement is None}
        positions = [i for i in original if i not in withdrawn]
        sources = [next((j for j, e in enumerate(changed) if e.index == i), None) for i in positions]
        sources.extend(j for j, e in enumerate(changed) if e.index is None)
        edit = sources[tail[0]]
        if edit is None:
            # A withdrawal elsewhere can invalidate a link in a previously untouched section.
            path = (field,)
            previous_rows = result[path].dependent_rows if path in result else ()
            result[path] = dependent_edit_problem(field, {*previous_rows, positions[tail[0]]})
        else:
            path = (field, edit, 'replacement', *tail[1:])
            result[path] = Problem(path, issue.reason, issue.annotation,
                                   isolate=(field, edit) if issue.isolate is not None else None,
                                   members=issue.members, category=issue.category,
                                   dependent_rows=issue.dependent_rows)
    return list(result.values())


def revision_view(draft):
    # Historical drafts predate local IDs. The saved original remains untouched.
    reserved = {action.action_id for action in draft.actions}
    actions = []
    next_id = 1
    for action in draft.actions:
        if action.action_id is None:
            while f'A{next_id}' in reserved:
                next_id += 1
            action = action.model_copy(update={'action_id': f'A{next_id}'})
            next_id += 1
        actions.append(action)
    return draft.model_copy(update={'actions': actions})


def _carry_pharmacy_scope(previous, replacement, reason):
    if (previous.pharmacy_match and previous.pharmacy_match.status in {'unreviewed', 'unsafe'}
            and any(target.startswith('chair_delta/') for target in previous.pharmacy_match.check_targets)
            and previous.alternatives != replacement.alternatives):
        alternatives = '；'.join(replacement.alternatives) or '无'
        change = f'备选方案变更，需药学核对当前备选（{alternatives}）。'
        if replacement.pharmacy_change:
            change = f'{replacement.pharmacy_change} {change}'
        return replacement.model_copy(update={'pharmacy_change': change,
                                              'pharmacy_conditions': replacement.pharmacy_conditions or previous.pharmacy_conditions})
    if replacement.pharmacy_change:
        return replacement
    conditions = replacement.pharmacy_conditions or previous.pharmacy_conditions
    change = previous.pharmacy_change
    if needs_pharmacy_review(previous) and not (conditions or needs_pharmacy_review(replacement) or change):
        change = '修订已移除原行动的药学核对对象，需确认范围变更。' + reason
    return replacement.model_copy(update={'pharmacy_change': change, 'pharmacy_conditions': conditions})


def apply_revision(initial, revision):
    updates = {}
    original_ids = {action.action_id for action in initial.actions}
    for field in DRAFT_SECTIONS:
        original = getattr(initial, field)
        replacements = {}
        appended = []
        for j, edit in enumerate(getattr(revision, field)):
            index, replacement = edit.index, edit.replacement
            if not edit.reason.strip():
                raise LocalError(Problem((field, j, 'reason'), f'{field} edits require a substantive reason'))
            if index is None:
                if replacement is None:
                    raise OutputValidationError(f'{field} append requires replacement content')
                if field == 'actions' and replacement.action_id in original_ids:
                    raise LocalError(Problem((field, j, 'replacement', 'action_id'), 'appended action must use a new local action_id'))
                if field == 'actions' and not needs_pharmacy_review(replacement):
                    # A different local ID does not remove the scope of a verbatim proposal.
                    for previous in initial.actions:
                        if (previous.action, previous.kind, previous.intent) == (
                                replacement.action, replacement.kind, replacement.intent) and needs_pharmacy_review(previous):
                            replacement = _carry_pharmacy_scope(previous, replacement, edit.reason)
                appended.append(replacement)
                continue
            if index >= len(original) or index in replacements:
                raise LocalError(Problem((field, j, 'index'), f'{field} edit index {index} must identify a distinct original item '
                                         f'(original count {len(original)}, zero-based). To add an item, use index null.', int | None))
            if field == 'actions' and replacement is not None and replacement.action_id != original[index].action_id:
                raise LocalError(Problem((field, j, 'replacement', 'action_id'), 'an action replacement must preserve its original action_id'))
            if field == 'actions' and replacement is not None:
                replacement = _carry_pharmacy_scope(original[index], replacement, edit.reason)
            replacements[index] = replacement
        if replacements or appended:
            updates[field] = [replacements.get(i, value) for i, value in enumerate(original)
                              if i not in replacements or replacements[i] is not None] + appended
    if updates.get('actions', initial.actions):
        if issue := action_reason_problem(True, revision.no_action_reason):
            raise LocalError(issue)
        updates['no_action_reason'] = None
    elif revision.no_action_reason is not None:
        updates['no_action_reason'] = revision.no_action_reason
    return initial.model_copy(update=updates)


def _reviewed_value(field, item, category):
    if not isinstance(item, BaseModel):
        return item
    ignore = {'priority', 'action_id', 'pharmacy_change', 'source_status'}
    if category != 'pharmacy':
        ignore.update({'pharmacy_review_status', 'pharmacy_match'})
    return item.model_dump(exclude=ignore)


def _clinical_content(value, references, path=()):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key in {'p_refs', 'e_refs'}:
                references[(*path, key)] = set(item)
            else:
                result[key] = _clinical_content(item, references, (*path, key))
        return result
    if isinstance(value, list):
        return [_clinical_content(item, references, (*path, i)) for i, item in enumerate(value)]
    if isinstance(value, str):
        return ' '.join(value.split())
    return value


def _substantive_change(field, before, after, category):
    if after is None:
        return False
    before_refs, after_refs = {}, {}
    former = _clinical_content(_reviewed_value(field, before, category), before_refs)
    current = _clinical_content(_reviewed_value(field, after, category), after_refs)
    return former != current or any(refs - before_refs.get(path, set()) for path, refs in after_refs.items())


def _edit_changes(field, before, after, edit, category):
    if edit.index is None:
        if edit.replacement is None:
            return False
        appended = _clinical_content(_reviewed_value(field, edit.replacement, category), {})
        return all(_clinical_content(_reviewed_value(field, item, category), {}) != appended
                   for item in before)
    original = before[edit.index]
    if any(not _substantive_change(field, original, item, category) for item in after):
        return False
    if edit.replacement is None:
        # A withdrawn action needs a visible clinical disposition to close its finding.
        return field != 'actions'
    current = edit.replacement
    if field == 'actions':
        current = next((item for item in after if item.action_id == current.action_id), None)
    return _substantive_change(field, original, current, category)


def _section_changed(field, initial, draft, category):
    before = [_reviewed_value(field, row, category) for row in getattr(initial, field)]
    after = [_reviewed_value(field, row, category) for row in getattr(draft, field)]
    if field == 'actions':
        # Reordering an action list can leave every clinical proposal identical.
        for item in before:
            if item not in after:
                return True
            after.remove(item)
        return bool(after)
    return before != after


def _linked_change(field, initial, draft, edits, finding_index, category, *, existing_only=False):
    if edits is None or not _section_changed(field, initial, draft, category):
        return False
    before, after = getattr(initial, field), getattr(draft, field)
    return any(finding_index in edit.finding_indices and (not existing_only or edit.index is not None)
               and _edit_changes(field, before, after, edit, category)
               for edit in getattr(edits, field))


def _withdrawal_obscures_target(initial, field, index, withdrawn):
    if not withdrawn:
        return False
    if field == 'report' or (field == 'actions' and not index):
        return True
    if field in ('sequence', 'decision_gaps'):
        rows = getattr(initial, field)
        affected = [rows[int(index)]] if index else rows
        return any(withdrawn.intersection(row.action_ids) for row in affected)
    return False


def _retained_row_position(index, section_edits):
    removed = {edit.index for edit in section_edits if edit.replacement is None}
    if index not in removed:
        return index - sum(i < index for i in removed)
    return None


def _withdrawn_finding(finding, target):
    # Preserve the former target for review without granting a current-draft selector.
    return finding.model_copy(update={'target': f'withdrawn/{target}',
                                      'repairable_with_current_sources': False})


def _finding_correction(finding):
    # A restated description or a new supporting citation can ask for the same correction.
    return (finding.scope, finding.category, ' '.join(finding.required_change.split()))


def _finding_observation(finding):
    return (finding.scope, finding.category, ' '.join(finding.description.split()),
            frozenset(finding.p_refs), frozenset(finding.e_refs))


def unresolved_findings(initial, draft, prior_findings, audit, edits=None, *, repeated=(), verified=None,
                        prior_unresolved=()):
    if not audit:
        return []
    unresolved = []
    resolved = set(audit.resolved_prior_findings)
    verified = verified if verified is not None else set()
    continuing = [finding for finding in audit.findings if finding.scope == 'decision'
                  and (finding.severity != 'minor' or finding.category == 'evidence')]
    corrections_reported = {(finding.target, _finding_correction(finding)) for finding in continuing}
    observations_reported = {(finding.target, _finding_observation(finding)) for finding in continuing}
    corrections = corrective_targets(draft)
    new_corrections = {row.target for row in draft.specialist_dispositions
                       if row.target in corrections and all(
                           _substantive_change('specialist_dispositions', old, row, 'specialist_coverage')
                           for old in initial.specialist_dispositions)}
    reason_changed = _clinical_content(initial.no_action_reason, {}) != _clinical_content(draft.no_action_reason, {})
    source_only = {finding.target for finding in audit.findings if finding.scope == 'source_opinion'}
    action_positions = {action.action_id: position for position, action in enumerate(draft.actions)}
    withdrawn = {action.action_id for action in initial.actions} - action_positions.keys()
    for finding_index, former in enumerate(prior_findings):
        field, _, index = former.target.partition('/')
        source_binding = (former.severity == 'minor' and former.scope == 'decision' and former.category == 'evidence'
                          and (former in prior_unresolved or (
                              field in DRAFT_SECTIONS and index.isdecimal()
                              and getattr(getattr(initial, field)[int(index)], 'source_status', None) == 'unresolved')))
        if former.severity == 'minor' and not source_binding:
            continue
        if any(path == former.target or path.startswith(former.target + '/') for path in repeated):
            unresolved.append(former.model_copy(update={'scope': 'decision'}))
            continue
        if former.scope == 'source_opinion':
            retained = any(row in initial.specialist_dispositions and row.target == former.target
                           and row.disposition in CORRECTIVE_DISPOSITIONS for row in draft.specialist_dispositions)
            if retained or former.target in source_only:
                if finding_index in resolved:
                    verified.add(finding_index)
                continue
            former = former.model_copy(update={'scope': 'decision'})
        recurrence_target = former.target
        section_edits = getattr(edits, field, ())
        retained_position = None
        if index and field in DRAFT_SECTIONS:
            original_index = int(index)
            original = getattr(initial, field)[original_index]
            retained_position = (action_positions.get(original.action_id) if field == 'actions' and original.action_id
                                 else _retained_row_position(original_index, section_edits))
            if retained_position is not None and retained_position < len(getattr(draft, field)):
                recurrence_target = f'{field}/{retained_position}'
            else:
                retained_position = None
        if source_binding and retained_position is not None:
            current = getattr(draft, field)[retained_position]
            if getattr(current, 'source_status', None) == 'unresolved':
                unresolved.append(former.model_copy(update={'target': recurrence_target}))
                continue
        action_scope = not index and field in ('report', 'actions') and former.category in {'clinical_safety', 'pharmacy'}
        allows_missing_item = former.category in {'omission', 'specialist_coverage'}
        if _withdrawal_obscures_target(initial, field, index, withdrawn):
            unresolved.append(_withdrawn_finding(former, former.target))
            continue
        if action_scope and len(initial.actions) > 1:
            # A broad finding cannot identify which existing action a revision had to correct.
            unresolved.append(former)
            continue
        if field == 'specialists':
            handled = former.target in corrections and any(
                _linked_change(section, initial, draft, edits, finding_index, former.category, existing_only=True)
                for section in ('current_status', 'timeline', 'actions', 'sequence', 'specialist_differences')
            )
            if not handled and edits is not None:
                handled = any(finding_index in edit.finding_indices and edit.replacement is not None
                              and edit.replacement.target in new_corrections
                              and (edit.replacement.target == former.target
                                   or edit.replacement.target.startswith(former.target + '/'))
                              for edit in edits.specialist_dispositions)
            targets = [] if finding_index in resolved and handled else [former.target]
        elif field == 'report':
            sections = ('actions',) if action_scope and initial.actions else DRAFT_SECTIONS
            changed = (edits is not None and finding_index in edits.no_action_reason_finding_indices
                       and reason_changed) or any(
                _linked_change(section, initial, draft, edits, finding_index, former.category,
                               existing_only=True)
                for section in sections)
            targets = [] if changed and finding_index in resolved else ['report']
        elif field == 'no_action_reason':
            linked = edits is not None and finding_index in edits.no_action_reason_finding_indices
            targets = [] if linked and reason_changed and finding_index in resolved else [field]
        elif field in DRAFT_SECTIONS:
            before, after = getattr(initial, field), getattr(draft, field)
            if not index:
                changed = _linked_change(field, initial, draft, edits, finding_index, former.category,
                                         existing_only=not allows_missing_item)
                targets = [] if changed else [field]
            else:
                old = before[int(index)]
                unchanged = [f'{field}/{position}' for position, item in enumerate(after)
                             if not _substantive_change(field, old, item, former.category)]
                linked = any(edit.index == int(index) and finding_index in edit.finding_indices
                             and _edit_changes(field, before, after, edit, former.category)
                             for edit in section_edits)
                binding_already_changed = (source_binding and former in prior_unresolved and retained_position is not None
                                           and getattr(old, 'source_status', None) != 'unresolved'
                                           and _reviewed_value(field, old, former.category)
                                           == _reviewed_value(field, after[retained_position], former.category))
                if binding_already_changed and finding_index in resolved:
                    targets = []
                elif unchanged:
                    targets = unchanged
                elif linked and finding_index in resolved:
                    targets = []
                elif retained_position is None:
                    target = f'actions/{old.action_id}' if field == 'actions' and old.action_id else former.target
                    unresolved.append(_withdrawn_finding(former, target))
                    continue
                else:
                    targets = [recurrence_target]
            if not targets and finding_index not in resolved:
                targets = [field]
        else:
            targets = [former.target]
        if not targets and ((recurrence_target, _finding_correction(former)) in corrections_reported
                            or (recurrence_target, _finding_observation(former)) in observations_reported):
            targets = [recurrence_target]
        if not targets:
            verified.add(finding_index)
        for target in targets:
            unresolved.append(former.model_copy(update={'target': target}))
    return unresolved


def revision_row_keys(draft, *, previous=None, edits=None, round_number=0):
    """Follow retained rows through replacements and position changes during this run."""
    keys = {}
    for field in DRAFT_SECTIONS:
        original = previous[field] if previous is not None else ()
        removed = {edit.index for edit in getattr(edits, field) if edit.replacement is None} if edits else set()
        retained = [key for i, key in enumerate(original) if i not in removed]
        keys[field] = retained + [(round_number, i) for i in range(len(retained), len(getattr(draft, field)))]
    return keys


def material_issue_keys(row_keys, findings):
    topics = set()
    for finding in findings:
        field, _, index = finding.target.partition('/')
        target = (field, *row_keys[field][int(index)]) if index and field in row_keys else finding.target
        topics.add((target, _finding_correction(finding)))
    return topics
