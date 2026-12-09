from __future__ import annotations

import json
import re
from collections import Counter
from typing import Literal

from pydantic import Field

from mdt_v10.llm import OutputValidationError
from mdt_v10.models import StrictModel

from .evidence import LABEL_ALIASES, LABEL_DRUGS, label_identity, matches_label_form, normalized
from .models import DrugComponent, EvidenceParameter, MDTAction, MedicationUse, PRef, PharmacyCheck, PharmacyMatch, ProcedureSafety
from .validation import LocalError, pharmacy_check_problems


MEDICATION_CLASS = re.compile(
    r'糖皮质激素|皮质(?:类固醇|激素)|类固醇|抗癫痫(?:药|治疗)|抗凝(?:药|剂|治疗)|抗血小板(?:药|治疗)|'
    r'降颅压药|镇痛药|止吐药|(?:靶向|免疫|全身|脱水|激素|鞘内)治疗|化疗|化学治疗|'
    r'\b(?:corticosteroid|glucocorticoid|steroid|anticonvulsant|antiepileptic|anticoagulant|'
    r'antiplatelet|antiemetic|analgesic)s?\b|\b(?:chemotherapy|immunotherapy|targeted therapy|systemic therapy)\b',
    re.IGNORECASE,
)
NAMED_MEDICATION = re.compile(
    '|'.join(re.escape(name) for name in LABEL_ALIASES if not name.isascii())
    + r'|\b(?:' + '|'.join(re.escape(name) for name in sorted(LABEL_DRUGS | LABEL_ALIASES.keys())
                         if name.isascii()) + r')\b', re.IGNORECASE)
CONTRAST_EXPOSURE = re.compile(
    r'增强\s*(?:(?:头颅|颅脑|脑部)\s*)?(?:MRI|MR\b|CT|磁共振)|(?:MRI|MR\b|CT|磁共振)\s*增强|对比剂|造影剂|含钆|'
    r'\b(?:contrast[- ]enhanced|post[- ]?contrast|gadolinium|contrast media|'
    r'(?:w/|with(?: (?:and without|intravenous|iv))?) contrast|DSC|DCE)\b',
    re.IGNORECASE)
PERFUSION_IMAGING = re.compile(r'灌注(?:成像|检查|序列|\s*(?:MRI|MR\b|CT))|(?:MRI|MR\b|CT).*灌注|'
                               r'\b(?:perfusion|PWI)\b', re.IGNORECASE)
NONCONTRAST = re.compile(r'无增强|不增强|无(?:需)?对比剂|不使用(?:钆)?对比剂|平扫|动脉自旋标记|'
                         r'\b(?:non[- ]?contrast|(?<!with and )without contrast|ASL)\b', re.IGNORECASE)
RECORD_REVIEW = re.compile(r'^\s*(?:(?:优先|尽快|紧急|先行?|应先)?(?:调阅|调取|查阅|复阅|阅片|复核既往)|'
                           r'(?:review|retrieve|obtain)\b.*\b(?:records?|prior|previous|archived)\b)', re.IGNORECASE)
NEW_EXPOSURE = re.compile(r'加做|安排|行(?:头颅|颅脑|脑|增强)|复查|补做|补充检查|给予|拟用|用药|'
                          r'\b(?:order|perform|repeat|administer|prescribe|start|resume)\b', re.IGNORECASE)
ACTION_CLAUSE = re.compile(r'[。；;，,\n]|\b(?:then|followed by)\b|必要时|如需', re.IGNORECASE)


class MedicationReport(StrictModel):
    role: Literal['prepare', 'primary_oncology', 'oncology_pharmacy']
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
    pharmacy_change: str | None = Field(default=None, exclude_if=lambda value: value is None)
    prerequisites: list[str] = Field(default_factory=list)
    p_refs: list[PRef]
    patient_source_unbound: bool = Field(default=False, exclude_if=lambda value: not value)
    medication_reports: list[MedicationReport] = Field(default_factory=list)


def pharmacy_reference(value, allowed):
    """Resolve an explicit RX label, optionally followed by a single annotation."""
    if not isinstance(value, str):
        return None, None
    if value in allowed:
        return value, None
    parts = value.split(maxsplit=1)
    if (len(parts) == 2 and parts[0] in allowed
            and not re.search(r'RX[0-9]+', parts[1], flags=re.IGNORECASE)):
        return parts[0], parts[1]
    return None, None


def bind_delta_isolations(items, targets, by_id):
    allowed = {target.id for target in targets}
    aliases = {label: path for label, path in by_id.items() if path in allowed}
    bound = []
    for item in items:
        row = json.loads(item.submitted_json)
        label, _ = pharmacy_reference(row.get('target') if isinstance(row, dict) else None, aliases)
        bound.append((aliases.get(label), item))
    return bound


def component_key(component):
    name, route, formulation = label_identity(component)
    return name, route or normalized(component.route), formulation


def medication_episode_key(medication):
    # An undated past course and current use can both be true for the same drug.
    past_only = medication.event_date is None and medication.status == 'historical'
    return (*component_key(medication.component), medication.event_date, past_only)


def reconciliation_limitations(reconciled):
    return [f"信息缺口（未作为药物核对目标）：{row.component.name}。{row.actual_use}"
            for row in reconciled if row.entry_kind == 'information_gap']


def collect_targets(prepared, upstream, *, chair_actions=(), reconciled=()):
    medications = [('prepare', prepared.actual_medications)]
    for run in upstream:
        if run.record.role == 'primary_oncology' and run.opinion:
            medications.append(('primary_oncology', run.opinion.specialty_details.actual_medications))
    if reconciled:
        medications.append(('oncology_pharmacy', reconciled))
    episodes = {}
    for role, rows in medications:
        for row in rows:
            if getattr(row, 'entry_kind', 'medication') == 'information_gap':
                continue
            key = medication_episode_key(row)
            report = MedicationReport(role=role, medication=row)
            group = episodes.setdefault(key, [])
            if report not in group:
                group.append(report)
    targets = []
    for reports in episodes.values():
        # Keep counterevidence about a current episode, even when one source calls it stopped.
        if all(r.medication.status in {'historical', 'stopped'} and not r.medication.historical_relevance
               for r in reports):
            continue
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
        procedure_safety = explicit_procedure_scope(action.procedure) or action.pharmacy_procedure
        scope = dict(action_path=prefix, context=action.action, regimen=action.components, parameters=action.parameters,
                     procedure=action.procedure if procedure_safety else None, procedure_safety=procedure_safety,
                     pharmacy_conditions=action.pharmacy_conditions, prerequisites=action.prerequisites, p_refs=action.p_refs,
                     pharmacy_change=getattr(action, 'pharmacy_change', None),
                     patient_source_unbound=isinstance(action, MDTAction) and action.source_status == 'unresolved')
        for component_index, component in enumerate(action.components):
            targets.append(PharmacyTarget(id=f'{prefix}/components/{component_index}', kind='component',
                                          components=[component], **scope))
        if len(action.components) > 1:
            targets.append(PharmacyTarget(id=f'{prefix}/combination', kind='combination', components=action.components, **scope))
        if procedure_safety and identified_name(action.procedure):
            targets.append(PharmacyTarget(id=f'{prefix}/procedure', kind='procedure', components=action.components, **scope))
    return targets


def supplement_reconciliation(prepared, upstream, pharmacist, original_targets, evidence):
    """Attach the pharmacist's P-backed observations after base review, keeping its original target IDs."""
    new = collect_targets(prepared, upstream, reconciled=pharmacist.reconciled_medications)
    positions = {medication_episode_key(t.medication_reports[0].medication): i for i, t in enumerate(original_targets)
                 if t.kind == 'actual_medication'}
    targets = list(original_targets)
    next_id = len(positions)
    for target in new:
        if target.kind != 'actual_medication':
            continue
        index = positions.get(medication_episode_key(target.medication_reports[0].medication))
        if index is None:
            targets.append(target.model_copy(update={'id': f'actual_medications/{next_id}'}))
            next_id += 1
        else:
            targets[index] = target.model_copy(update={'id': original_targets[index].id})
    return targets, complete_checks(pharmacist.checks, targets, evidence)


def target_key(target):
    components = tuple(sorted(component_key(component) for component in target.components))
    regimen = tuple(sorted(component_key(component) for component in target.regimen))
    parameters = tuple(sorted((normalized(param.name), normalized(param.value), normalized(param.unit),
                               safety_conditions(param.conditions))
                              for param in target.parameters))
    return (target.kind, components, regimen, parameters, target.procedure_safety, normalized(target.procedure),
            safety_conditions(target.pharmacy_conditions))


def safety_conditions(values):
    return tuple(sorted({normalized(value) for value in values}))


def identified_name(name):
    # Explicit missing values from reconciliation can remain in the record.
    value = re.sub(r'^[\W_]+|[\W_]+$', '', normalized(name or ''))
    if re.fullmatch(r'(?:操作(?:名称)?|术式|药物(?:名称)?|药品(?:名称)?|药名)[\s:：]*(?:不详|未知|未明确|不明确|未注明|未提供|待定|待核实)', value):
        return False
    return bool(value) and value not in {
        'unknown', 'unspecified', 'unidentified', 'not known', 'not reported', 'not specified',
        'unknown medication', 'unknown drug', 'n/a', 'na', 'none', 'null',
        '未知', '不详', '不明确', '未明确', '未注明', '未提供', '药名不详', '药物不详',
        'unknown procedure', 'unspecified procedure', '操作不详', '术式不详', '待定', '待核实',
    }


def identified_component(component):
    return identified_name(component.name) and not MEDICATION_CLASS.fullmatch(normalized(component.name))


def _intervention_clauses(text):
    return (part for part in ACTION_CLAUSE.split(text or '')
            if part.strip() and (not RECORD_REVIEW.search(part) or NEW_EXPOSURE.search(part)))


def _procedure_exposure(text, *, include_unspecified_perfusion):
    return any(CONTRAST_EXPOSURE.search(NONCONTRAST.sub('', part))
               or (include_unspecified_perfusion and PERFUSION_IMAGING.search(part) and not NONCONTRAST.search(part))
               for part in _intervention_clauses(text))


def explicit_procedure_scope(procedure):
    if _procedure_exposure(procedure, include_unspecified_perfusion=False):
        return 'contrast'


def _names_in(excerpt, names):
    normalized_excerpt = normalized(excerpt)
    return bool(names) and all(identified_name(name) and
                               re.search(r'(?<![a-z0-9])' + re.escape(name) + r'(?![a-z0-9])', normalized_excerpt)
                               for name in names)


def _sourced_check(target, check, evidence):
    if any(not identified_component(c) for c in [*target.components, *target.regimen]):
        return False
    if target.kind == 'actual_medication':
        return all(set(row.medication.p_refs) & set(check.p_refs) for row in target.medication_reports)
    if target.kind == 'procedure':
        if not identified_name(target.procedure):
            return False
        procedure = normalized(target.procedure or '')
        for item in evidence:
            if item.source_type not in {'guideline', 'paper', 'label'}:
                continue
            # The pharmacist can identify the relevant passage across languages.
            # The auditor checks its meaning in the patient and procedure context.
            quote = (check.support_excerpt or '').strip()
            if ((quote and quote in item.excerpt)
                    or procedure and procedure in normalized(item.excerpt)):
                return True
        return False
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


def missing_check(target):
    return PharmacyCheck(target=target.id, status='unreviewed',
                         assessment='药学输出未提供该项的来源与执行前提。', p_refs=target.p_refs)


def complete_checks(checks, targets, evidence, *, field=('checks',), fill_missing=True):
    allowed = {target.id: target for target in targets}
    assigned = {}
    problems = list(pharmacy_check_problems([check.model_dump() for check in checks], allowed, field))
    if problems:
        raise LocalError(*problems)
    for check in checks:
        target = allowed[check.target]
        if target.kind == 'actual_medication' and check.status in {'reviewed', 'conditional'}:
            # Keep any external rule separate from the patient evidence of actual use.
            quote = (check.support_excerpt or '').strip()
            refs = [ref for ref in check.e_refs if quote and quote in evidence[ref].excerpt]
            check = check.model_copy(update={'e_refs': refs, 'support_excerpt': quote if refs else None})
        if check.status in {'conditional', 'reviewed'} and not _sourced_check(target, check, [evidence[ref] for ref in check.e_refs]):
            check = check.model_copy(update={'status': 'unreviewed', 'e_refs': [], 'support_excerpt': None,
                                            'assessment': '来源或病历记录不足以核对该项。'})
        if target.kind == 'actual_medication' and check.status == 'reviewed':
            states = {r.medication.status for r in target.medication_reports}
            if len(states) > 1:
                check = check.model_copy(update={'status': 'conditional',
                    'assessment': '同一用药的来源状态有分歧，需对账。' + check.assessment})
        # A negative safety assessment is retained for independent verification even if it relies on P alone.
        assigned[check.target] = check
    return [assigned.get(target.id) or missing_check(target) for target in targets
            if target.id in assigned or (fill_missing and not target.patient_source_unbound)]


def _matching_groups(required, targets):
    if any(not identified_component(c) for target in required for c in target.regimen):
        return []
    by_path = {}
    for target in targets:
        if target.action_path:
            by_path.setdefault(target.action_path, {}).setdefault(target_key(target), []).append(target)
    keys = {target_key(target) for target in required}
    return [[target for key, group in available.items() if key in keys for target in group]
            for available in by_path.values() if keys <= available.keys()]


def missing_procedure_target(action):
    procedure = action.procedure
    if action.pharmacy_procedure and not identified_name(procedure):
        return True
    if action.intent not in {'consider', 'conditional'}:
        return False
    if action.kind == 'surgery':
        return not (identified_name(procedure) and action.pharmacy_procedure)
    inferred_scope = explicit_procedure_scope(procedure)
    if any(_procedure_exposure(value, include_unspecified_perfusion=True)
           for value in action.alternatives):
        return True
    possible_exposures = [action.action, *(value for value in action.prerequisites if NEW_EXPOSURE.search(value))]
    if not (inferred_scope or action.pharmacy_procedure == 'contrast') and any(
            _procedure_exposure(value, include_unspecified_perfusion=False) for value in possible_exposures):
        return True
    if identified_name(procedure) and (inferred_scope or action.pharmacy_procedure or NONCONTRAST.search(procedure)):
        return False
    return any(_procedure_exposure(value, include_unspecified_perfusion=True)
               for value in (action.action, procedure, *action.prerequisites))


def needs_pharmacy_review(action):
    return bool(action.components or action.pharmacy_procedure or action.pharmacy_conditions
                or explicit_procedure_scope(action.procedure)
                or getattr(action, 'pharmacy_change', None) or missing_procedure_target(action)
                or undefined_regimen(action))


def undefined_regimen(action):
    if action.components:
        if not all(map(identified_component, action.components)):
            return True
        covered = {component_key(component)[0] for component in action.components}
        for value in action.alternatives:
            for part in _intervention_clauses(value):
                named = {LABEL_ALIASES.get(normalized(match[0]), normalized(match[0]))
                         for match in NAMED_MEDICATION.finditer(part)}
                if named - covered or (not named and MEDICATION_CLASS.search(part)):
                    return True
        return False
    if action.intent not in {'consider', 'conditional'}:
        return False
    return action.kind == 'systemic' or any(
        MEDICATION_CLASS.search(part) or NAMED_MEDICATION.search(part)
        for value in (action.action, *action.alternatives)
        for part in _intervention_clauses(value)
    )


def same_delta_scope(previous, current):
    return (previous.id == current.id
            and target_key(previous) == target_key(current)
            and previous.pharmacy_change == current.pharmacy_change
            and previous.patient_source_unbound == current.patient_source_unbound
            and safety_conditions(previous.prerequisites) == safety_conditions(current.prerequisites)
            and set(previous.p_refs) <= set(current.p_refs))


def action_statuses(actions, targets, checks, *, owner='chair', fresh_ids=()):
    by_id = {check.target: check for check in checks}
    check_counts = Counter(check.target for check in checks)
    target_counts = Counter(target.id for target in targets)
    statuses = []
    for required_action in actions:
        required = action_targets([required_action], owner)
        status = 'unreviewed' if needs_pharmacy_review(required_action) else 'not_applicable'
        updates = {'pharmacy_review_status': status}

        matches = []
        compatible = targets
        exact_delta = set()
        is_chair = isinstance(required_action, MDTAction)
        if is_chair:
            # The provider and previous draft are never authoritative for these fields.
            updates['pharmacy_match'] = None
            current = {target.id: target for target in action_targets([required_action], 'chair_delta')}
            if required_action.action_id in fresh_ids:
                compatible = ()
            else:
                # Delta describes one action and its patient-specific premises.
                # An older check may still apply after rewording or adding a source.
                compatible = [
                    target for target in targets
                    if (not required_action.pharmacy_change and not target.id.startswith('chair_delta/'))
                    or (target.id in current and same_delta_scope(target, current[target.id]))
                ]
            exact_delta = {target.id for target in compatible
                           if target == current.get(target.id) and target_counts[target.id] == check_counts[target.id] == 1}

        identified = not (missing_procedure_target(required_action) or undefined_regimen(required_action))
        for group in _matching_groups(required, compatible) if required and identified else ():
            if not all(target_counts[target.id] == check_counts[target.id] == 1 for target in group):
                continue
            states = {by_id[target.id].status for target in group}
            status_for_group = next(state for state in ('unsafe', 'unreviewed', 'conditional', 'reviewed') if state in states)
            if is_chair and status_for_group in {'reviewed', 'conditional'} and any(
                safety_conditions(target.prerequisites) != safety_conditions(required[0].prerequisites)
                or not set(target.p_refs) <= set(required[0].p_refs) for target in group
            ):
                continue
            matches.append(PharmacyMatch(check_targets=[target.id for target in group], status=status_for_group))

        applicable_delta = set()
        if is_chair:
            applicable_delta = {target.id for target in compatible if target.id in current
                                and target_counts[target.id] == check_counts[target.id] == 1}
        exact_pending = [check.target for check in checks
                         if check.target in exact_delta and check.status == 'unreviewed']
        partial_objections = {check.target for check in checks
                              if check.target in applicable_delta and check.status == 'unsafe'}
        preference = ('unsafe', 'reviewed', 'conditional', 'unreviewed')
        best_match = min(matches, key=lambda match: (
            match.status != 'unsafe', not set(match.check_targets) <= exact_delta,
            preference.index(match.status)), default=None)
        if partial_objections and (best_match is None or best_match.status != 'unsafe'
                                   or not partial_objections <= set(best_match.check_targets)):
            # A complete assessment can coexist with a more specific objection.
            objection_targets = best_match.check_targets if best_match and best_match.status == 'unsafe' else []
            pending = partial_objections | set(exact_pending) | set(objection_targets)
            best_match = PharmacyMatch(check_targets=[check.target for check in checks if check.target in pending],
                                       status='unsafe')
        if best_match:
            if not is_chair or best_match.status == 'unsafe':
                updates['pharmacy_review_status'] = best_match.status
            if is_chair:
                updates['pharmacy_match'] = best_match
        elif exact_pending and required_action.action_id and status == 'unreviewed':
            updates['pharmacy_match'] = PharmacyMatch(check_targets=exact_pending, status='unreviewed')

        statuses.append(required_action.model_copy(update=updates))
    return statuses


def audited_actions(actions, confirmed):
    return [action.model_copy(update={'pharmacy_review_status': action.pharmacy_match.status})
            if action.pharmacy_match and (action.action_id in confirmed or action.pharmacy_match.status == 'unsafe')
            else action for action in actions]


def selected_delta_checks(actions, targets, checks, confirmed):
    """Keep original checks for an exact target and checks applied to a compatible replacement."""
    original = {target.id: target for target in targets}
    selected = set()
    for action in actions:
        current = action_targets([action], 'chair_delta')
        selected.update(target.id for target in current if original.get(target.id) == target)
        if not action.pharmacy_match:
            continue
        # Preserve the originating objection in the report. Positive
        # inheritance requires independent confirmation.
        inherited = action.pharmacy_match.status == 'unsafe' or action.action_id in confirmed
        if inherited:
            selected.update(key for key in action.pharmacy_match.check_targets if key in original)
    return [check for check in checks if check.target in selected]


def delta_targets(actions, targets, checks=None, *, owner='chair'):
    requested = []
    by_id = {check.target: check for check in checks or ()}
    for action in actions:
        group = action_targets([action], owner)
        if not group:
            continue
        matches = _matching_groups(group, targets)
        if checks is not None:
            ref = group[0]
            matches = [match for match in matches if all(
                safety_conditions(target.prerequisites) == safety_conditions(ref.prerequisites)
                and set(target.p_refs) <= set(ref.p_refs) for target in match)]
            if ref.p_refs and not any(by_id.get(t.id) and by_id[t.id].status == 'unsafe'
                                     for match in matches for t in match):
                matches = [match for match in matches if all(
                    by_id.get(t.id) and by_id[t.id].status != 'unreviewed' for t in match)]
        if action.pharmacy_change or not matches:
            requested.extend(group)
    return requested
