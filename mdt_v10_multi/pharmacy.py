from __future__ import annotations

import re
from typing import Literal

from pydantic import Field

from mdt_v10.llm import OutputValidationError
from mdt_v10.models import StrictModel

from .evidence import LABEL_ALIASES, label_identity, matches_label_form, normalized
from .models import DrugComponent, EvidenceParameter, MDTAction, MedicationUse, PRef, PharmacyCheck, PharmacyMatch, ProcedureSafety


class MedicationReport(StrictModel):
    role: Literal['prepare', 'primary_oncology']
    medication: MedicationUse


class PharmacyTarget(StrictModel):
    id: str
    kind: Literal['component', 'combination', 'procedure', 'actual_medication']
    context: str
    action_path: str | None = None
    components: list[DrugComponent] = Field(default_factory=list)
    procedure: str | None = None
    procedure_safety: ProcedureSafety | None = None
    regimen: list[DrugComponent] = Field(default_factory=list)
    parameters: list[EvidenceParameter] = Field(default_factory=list)
    pharmacy_conditions: list[str] = Field(default_factory=list)
    prerequisites: list[str] = Field(default_factory=list)
    p_refs: list[PRef]
    medication_reports: list[MedicationReport] = Field(default_factory=list)


def component_key(component):
    name, route, formulation = label_identity(component)
    return name, route or normalized(component.route), formulation


def collect_targets(prepared, upstream, *, chair_actions=()):
    medications = [('prepare', prepared.actual_medications)]
    for run in upstream:
        if run.record.role == 'primary_oncology' and run.opinion:
            medications.append(('primary_oncology', run.opinion.specialty_details.actual_medications))
    episodes = {}
    for role, rows in medications:
        for row in rows:
            if row.status in {'historical', 'stopped'} and not row.historical_relevance:
                continue
            name, route, form = component_key(row.component)
            key = name, route, form, row.event_date
            report = MedicationReport(role=role, medication=row)
            group = episodes.setdefault(key, [])
            if report not in group:
                group.append(report)
    targets = []
    for reports in episodes.values():
        first = reports[0].medication
        refs = list(dict.fromkeys(ref for report in reports for ref in report.medication.p_refs))
        targets.append(PharmacyTarget(id=f'actual_medications/{len(targets)}', kind='actual_medication',
                                      context=first.component.name, components=[first.component], p_refs=refs,
                                      medication_reports=reports))
    for run in upstream:
        if run.opinion:
            targets.extend(action_targets(run.opinion.proposed_actions, run.record.role))
    return [*targets, *action_targets(chair_actions, 'chair')]


def action_targets(actions, owner):
    targets = []
    for index, action in enumerate(actions):
        local_id = getattr(action, 'action_id', None)
        prefix = f'{owner}/actions/{local_id or index}'
        procedure_safety = action.pharmacy_procedure
        if not procedure_safety and action.kind == 'surgery' and action.procedure:
            procedure_safety = 'invasive'
        scope = dict(action_path=prefix, context=action.action, regimen=action.components, parameters=action.parameters,
                     procedure=action.procedure if procedure_safety else None, procedure_safety=procedure_safety,
                     pharmacy_conditions=action.pharmacy_conditions, prerequisites=action.prerequisites, p_refs=action.p_refs)
        for component_index, component in enumerate(action.components):
            targets.append(PharmacyTarget(id=f'{prefix}/components/{component_index}', kind='component',
                                          components=[component], **scope))
        if len(action.components) > 1:
            targets.append(PharmacyTarget(id=f'{prefix}/combination', kind='combination', components=action.components, **scope))
        if procedure_safety:
            targets.append(PharmacyTarget(id=f'{prefix}/procedure', kind='procedure', components=action.components, **scope))
    return targets


def target_key(target):
    components = tuple(sorted(component_key(component) for component in target.components))
    regimen = tuple(sorted(component_key(component) for component in target.regimen))
    parameters = tuple(sorted((normalized(param.name), normalized(param.value), normalized(param.unit))
                              for param in target.parameters))
    return target.kind, components, regimen, parameters, target.procedure_safety, normalized(target.procedure)


def _names_in(excerpt, names):
    normalized_excerpt = normalized(excerpt)
    return all(re.search(r'(?<![a-z0-9])' + re.escape(name) + r'(?![a-z0-9])', normalized_excerpt) for name in names)


def _sourced_check(target, check, evidence):
    if target.kind == 'actual_medication':
        # P can establish reconciliation status. Keep and cite discrepant reports.
        return all(set(row.medication.p_refs) & set(check.p_refs) for row in target.medication_reports)
    if target.kind == 'procedure':
        # A procedural condition can be supported by a drug label or perioperative evidence.
        return any(item.source_type in {'guideline', 'paper', 'label'} for item in evidence)
    components = target.components
    names = []
    for component in components:
        canonical = label_identity(component)[0]
        names.append((canonical, *(alias for alias, name in LABEL_ALIASES.items() if name == canonical)))
    for item in evidence:
        if item.source_type not in {'label', 'guideline', 'paper'}:
            continue
        if item.source_type == 'label':
            if len(components) != 1:
                continue
            drug, route, form = label_identity(components[0])
            identity = item.excerpt.split('\n', 1)[0]
            if route and identity.startswith(f'generic_name={drug};') and identity.endswith(f'route={route}'):
                section = item.excerpt.partition('\n\ndosage_forms_and_strengths\n')[2].split('\n\n', 1)[0]
                if matches_label_form(form, section):
                    return True
        elif names and all(any(_names_in(item.excerpt, [alias]) for alias in aliases) for aliases in names):
            return True
    return False


def complete_checks(checks, targets, evidence):
    allowed = {target.id: target for target in targets}
    assigned = {}
    for check in checks:
        if check.target not in allowed or check.target in assigned:
            raise OutputValidationError('pharmacy check target must be unique and supplied')
        target = allowed[check.target]
        if not (set(check.p_refs) & set(target.p_refs)):
            raise OutputValidationError('pharmacy check must cite a patient source from the target')
        if check.status in {'conditional', 'reviewed'} and not _sourced_check(target, check, [evidence[ref] for ref in check.e_refs]):
            check = check.model_copy(update={'status': 'unreviewed',
                                            'assessment': '来源或病历记录不足以核对该项。' + check.assessment})
        # A negative safety assessment is retained for independent verification even if it relies on P alone.
        assigned[check.target] = check
    return [assigned.get(target.id) or PharmacyCheck(target=target.id, status='unreviewed',
            assessment='药学输出未提供该项的来源与执行前提。', p_refs=target.p_refs) for target in targets]


def _matching_groups(required, targets):
    by_path = {}
    for target in targets:
        if target.action_path:
            by_path.setdefault(target.action_path, {}).setdefault(target_key(target), []).append(target)
    keys = {target_key(target) for target in required}
    return [[target for key, group in available.items() if key in keys for target in group]
            for available in by_path.values() if keys <= available.keys()]


def action_statuses(actions, targets, checks, *, owner='chair'):
    by_id = {check.target: check for check in checks}
    statuses = []
    for required_action in actions:
        required = action_targets([required_action], owner)
        # An active surgery proposal without an identified procedure cannot be cleared.
        missing_procedure = (required_action.kind == 'surgery' and required_action.intent in {'consider', 'conditional'}
                             and not required_action.procedure)
        status = 'unreviewed' if required or missing_procedure else 'not_applicable'
        updates = {'pharmacy_review_status': status}
        if isinstance(required_action, MDTAction):
            matches = []
            compatible = targets
            if required_action.pharmacy_change and required:
                reviewed_path = f'chair_delta/actions/{required_action.action_id}'
                compatible = [target for target in targets if target.action_path == reviewed_path]
            for group in _matching_groups(required, compatible) if required and not missing_procedure else ():
                if not all(target.id in by_id for target in group):
                    continue
                states = {by_id[target.id].status for target in group}
                status_for_group = next(state for state in ('unsafe', 'unreviewed', 'conditional', 'reviewed') if state in states)
                matches.append(PharmacyMatch(check_targets=[target.id for target in group], status=status_for_group))
            # Surface a documented safety concern before an otherwise usable match.
            preference = ('unsafe', 'reviewed', 'conditional', 'unreviewed')
            updates['pharmacy_match'] = min(matches, key=lambda match: preference.index(match.status), default=None)
        statuses.append(required_action.model_copy(update=updates))
    return statuses


def audited_actions(actions, confirmed):
    return [action.model_copy(update={'pharmacy_review_status': action.pharmacy_match.status})
            if action.pharmacy_match and (action.action_id in confirmed or action.pharmacy_match.status == 'unsafe')
            else action for action in actions]


def delta_targets(actions, targets, *, owner='chair'):
    requested = []
    for action in actions:
        group = action_targets([action], owner)
        if group and (action.pharmacy_change or not _matching_groups(group, targets)):
            requested.extend(group)
    return requested
