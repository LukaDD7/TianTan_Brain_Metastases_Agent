from __future__ import annotations

import re
from typing import Literal

from pydantic import Field

from mdt_v10.llm import OutputValidationError
from mdt_v10.models import StrictModel

from .evidence import LABEL_ALIASES, label_identity, matches_label_form, normalized
from .models import DrugComponent, EvidenceParameter, PRef, PharmacyCheck


class PharmacyTarget(StrictModel):
    id: str
    kind: Literal['component', 'combination', 'procedure', 'actual_medication']
    context: str
    components: list[DrugComponent] = Field(default_factory=list)
    procedure: str | None = None
    regimen: list[DrugComponent] = Field(default_factory=list)
    parameters: list[EvidenceParameter] = Field(default_factory=list)
    prerequisites: list[str] = Field(default_factory=list)
    p_refs: list[PRef]


def collect_targets(prepared, upstream, *, chair_actions=()):
    targets = []
    medication_rows = list(prepared.actual_medications)
    for run in upstream:
        if run.record.role == 'primary_oncology' and run.opinion:
            medication_rows.extend(run.opinion.specialty_details.actual_medications)
    seen = set()
    for row in medication_rows:
        key = component_key(row.component), row.status, normalized(row.actual_use), tuple(sorted(row.p_refs))
        if key in seen:
            continue
        seen.add(key)
        targets.append(PharmacyTarget(id=f'actual_medications/{len(targets)}', kind='actual_medication',
                                      context=f'{row.status}: {row.actual_use}', components=[row.component], p_refs=row.p_refs))
    for run in upstream:
        if run.opinion:
            targets.extend(action_targets(run.opinion.proposed_actions, run.record.role))
    targets.extend(action_targets(chair_actions, 'chair'))
    return targets


def action_targets(actions, owner):
    targets = []
    for index, action in enumerate(actions):
        prefix = f'{owner}/actions/{index}'
        scope = dict(regimen=action.components, parameters=action.parameters, procedure=action.procedure,
                     prerequisites=action.prerequisites)
        for component_index, component in enumerate(action.components):
            targets.append(PharmacyTarget(id=f'{prefix}/components/{component_index}', kind='component',
                                          context=action.action, components=[component], p_refs=action.p_refs, **scope))
        if len(action.components) > 1:
            targets.append(PharmacyTarget(id=f'{prefix}/combination', kind='combination', context=action.action,
                                          components=action.components, p_refs=action.p_refs, **scope))
        if action.procedure:
            targets.append(PharmacyTarget(id=f'{prefix}/procedure', kind='procedure', context=action.action,
                                          components=action.components, p_refs=action.p_refs, **scope))
    return targets


def component_key(component):
    name, route, formulation = label_identity(component)
    return name, route or normalized(component.route), formulation


def target_key(target):
    components = tuple(sorted(component_key(component) for component in target.components))
    regimen = tuple(sorted(component_key(component) for component in target.regimen))
    parameters = tuple(sorted((normalized(param.name), normalized(param.value), normalized(param.unit),
                               tuple(sorted(normalized(rule) for rule in param.conditions))) for param in target.parameters))
    prerequisites = tuple(sorted(normalized(rule) for rule in target.prerequisites))
    return (target.kind, components, regimen, parameters, normalized(target.procedure),
            tuple(sorted(target.p_refs)), prerequisites)


def _names_in(excerpt, names):
    normalized_excerpt = normalized(excerpt)
    return all(re.search(r'(?<![a-z0-9])' + re.escape(name) + r'(?![a-z0-9])', normalized_excerpt) for name in names)


def _sourced_check(target, evidence):
    if target.kind == 'procedure':
        procedure = normalized(target.procedure)
        terms = [term for term in re.findall(r'[a-z]+', procedure) if len(term) > 3]
        return bool(procedure) and any(item.source_type in {'guideline', 'paper'} and (
            _names_in(item.excerpt + ' ' + item.title, [procedure])
            or bool(terms) and _names_in(item.excerpt + ' ' + item.title, terms)
        ) for item in evidence)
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
        if not (set(check.p_refs) & set(allowed[check.target].p_refs)):
            raise OutputValidationError('pharmacy check must cite a patient source from the target')
        target = allowed[check.target]
        if check.status != 'unreviewed' and not _sourced_check(target, [evidence[ref] for ref in check.e_refs]):
            check = check.model_copy(update={'status': 'unreviewed', 'e_refs': [],
                                            'assessment': '已引来源未覆盖该成分、组合或操作。适用性仍待核实。'})
        assigned[check.target] = check
    return [assigned.get(target.id) or PharmacyCheck(target=target.id, status='unreviewed',
            assessment='药学输出未提供该项的来源与执行前提。', p_refs=target.p_refs) for target in targets]


def action_statuses(actions, targets, checks):
    admissible = {target.id: target for target in targets}
    mapped = {}
    rank = {'unreviewed': 0, 'conditional': 1, 'reviewed': 2}
    for check in checks:
        if check.target in admissible:
            key = target_key(admissible[check.target])
            if key not in mapped or rank[check.status] < rank[mapped[key]]:
                mapped[key] = check.status
    for index, action in enumerate(actions):
        required = action_targets([action], 'chair')
        ranks = [rank[mapped.get(target_key(target), 'unreviewed')] for target in required]
        if ((action.kind == 'systemic' and not action.components)
                or (action.kind in {'surgery', 'radiation', 'perioperative'} and not action.procedure)):
            ranks.append(0)
        status = ('unreviewed', 'conditional', 'reviewed')[min(ranks)] if ranks else 'not_applicable'
        actions[index] = action.model_copy(update={'pharmacy_review_status': status})
    return actions


def delta_targets(actions, targets):
    covered = {target_key(target) for target in targets}
    requested = []
    seen = set()
    for target in action_targets(actions, 'chair'):
        identity = target_key(target)
        if target.kind != 'procedure' and identity not in covered and identity not in seen:
            requested.append(target)
            seen.add(identity)
    return requested if any(target.kind == 'component' for target in requested) else []
