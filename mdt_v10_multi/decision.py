from __future__ import annotations

from mdt_v10.llm import OutputValidationError


DRAFT_SECTIONS = (
    'current_status', 'timeline', 'actions', 'sequence', 'specialist_differences',
    'specialist_dispositions', 'decision_gaps', 'uncertainties',
)
CORRECTIVE_DISPOSITIONS = {'correct', 'decline'}


def specialist_targets(specialists):
    targets = []
    for run in specialists:
        prefix = f'specialists/{run.record.role}'
        targets.append(prefix)
        if not run.opinion:
            continue
        opinion = run.opinion.model_dump(exclude={'role', 'execution_status'})
        details = opinion.pop('specialty_details')
        for fields, base in ((opinion, prefix), (details, f'{prefix}/specialty_details')):
            for field, items in fields.items():
                if isinstance(items, list):
                    targets.extend(f'{base}/{field}/{index}' for index in range(len(items)))
                elif items is not None:
                    targets.append(f'{base}/{field}')
    return targets


def audit_targets(draft, specialists):
    targets = ['report', 'no_action_reason']
    for field in DRAFT_SECTIONS:
        targets.append(field)
        targets.extend(f'{field}/{index}' for index in range(len(getattr(draft, field))))
    return [*targets, *specialist_targets(specialists)]


def corrective_targets(draft):
    return {item.target for item in draft.specialist_dispositions if item.disposition in CORRECTIVE_DISPOSITIONS}


def validate_dispositions(draft, specialists):
    active = {run.record.role for run in specialists if run.record.execution_status == 'completed' and run.opinion}
    if any(set(item.roles) - active for item in draft.specialist_differences):
        raise OutputValidationError('a difference must refer to completed specialists')
    allowed = set(specialist_targets(specialists))
    paths = [item.target for item in draft.specialist_dispositions]
    if len(set(paths)) != len(paths) or any(path not in allowed or path.split('/')[1] not in active for path in paths):
        raise OutputValidationError('each specialist disposition must identify one distinct completed opinion in specialist_targets')
    if any(target.count('/') < 2 for target in corrective_targets(draft)):
        raise OutputValidationError('a correction or nonadoption must identify the specific original opinion item')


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


def apply_revision(initial, revision):
    updates = {}
    original_ids = {action.action_id for action in initial.actions}
    for field in DRAFT_SECTIONS:
        original = getattr(initial, field)
        replacements = {}
        appended = []
        for edit in getattr(revision, field):
            index, replacement = edit.index, edit.replacement
            if not edit.reason.strip():
                raise OutputValidationError(f'{field} edits require a substantive reason')
            if index is None:
                if replacement is None:
                    raise OutputValidationError(f'{field} append requires replacement content')
                if field == 'actions' and replacement.action_id in original_ids:
                    raise OutputValidationError('appended action must use a new local action_id')
                appended.append(replacement)
                continue
            if index >= len(original) or index in replacements:
                raise OutputValidationError(f'{field} edit index must identify a distinct original item')
            if field == 'actions' and replacement is not None and replacement.action_id != original[index].action_id:
                raise OutputValidationError('an action replacement must preserve its original action_id')
            replacements[index] = replacement
        if replacements or appended:
            updates[field] = [replacements.get(i, value) for i, value in enumerate(original)
                              if i not in replacements or replacements[i] is not None] + appended
    if updates.get('actions', initial.actions):
        if revision.no_action_reason is not None:
            raise OutputValidationError('no_action_reason is only allowed when there are no actions')
        updates['no_action_reason'] = None
    elif revision.no_action_reason is not None:
        updates['no_action_reason'] = revision.no_action_reason
    return initial.model_copy(update=updates)


def unresolved_findings(initial, draft, prior_findings, audit):
    if not audit:
        return []
    unresolved = []
    resolved = set(audit.resolved_prior_findings)
    new_corrective = {
        row.target for row in draft.specialist_dispositions
        if row.disposition in CORRECTIVE_DISPOSITIONS and row not in initial.specialist_dispositions
    }
    source_only = {finding.target for finding in audit.findings if finding.scope == 'source_opinion'}
    for finding_index, former in enumerate(prior_findings):
        if former.severity == 'minor' or former.scope == 'source_opinion':
            continue
        field, _, index = former.target.partition('/')
        if field == 'specialists':
            # An original opinion remains immutable. Closure depends on the Chair's sourced
            # disposition and the independent review of how the decision now uses the opinion.
            handled = any(path == former.target or path.startswith(former.target + '/')
                          for path in new_corrective | source_only)
            if finding_index in resolved and handled:
                continue
            targets = [former.target]
        elif field in {'report', 'no_action_reason'}:
            before = initial.model_dump() if field == 'report' else initial.no_action_reason
            after = draft.model_dump() if field == 'report' else draft.no_action_reason
            targets = [former.target] if before == after or finding_index not in resolved else []
        elif field in DRAFT_SECTIONS:
            before, after = getattr(initial, field), getattr(draft, field)
            if not index:
                targets = [field] if before == after else []
            else:
                def clinical_value(item):
                    if field != 'actions':
                        return item
                    ignore = {'priority', 'action_id', 'pharmacy_change'}
                    if former.category != 'pharmacy':
                        ignore.update({'pharmacy_review_status', 'pharmacy_match'})
                    return item.model_dump(exclude=ignore)

                old = clinical_value(before[int(index)])
                targets = [f'{field}/{position}' for position, item in enumerate(after) if clinical_value(item) == old]
            if not targets and finding_index not in resolved:
                targets = [field]
        else:
            targets = [former.target]
        for target in targets:
            unresolved.append(former.model_copy(update={'target': target}))
    return unresolved
