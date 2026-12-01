from __future__ import annotations

import re
import unicodedata

from mdt_v10.dates import latest_date
from mdt_v10.llm import OutputValidationError

from .models import (
    RadiationDetails, SpecialistSection, SpecialistStatus,
)
from .pharmacy import action_statuses


TREATMENT = {'systemic', 'surgery', 'radiation', 'perioperative'}
NUMERIC = re.compile(r'(?<![0-9.])[0-9]+(?:\.[0-9]+)?(?![0-9.])')
EXEC_PARAMETER = re.compile(
    r'\d+(?:\.\d+)?\s*(?:mg|mcg|[μµu]g|g|mL|Gy|cGy|IU|U|fractions?|毫克|微克|克|毫升|戈瑞|次/日|次/天|分次)'
    r'(?![A-Za-z])|(?:停药|暂停|恢复|hold)\s*(?:前|后|for\s*)?\s*\d+\s*(?:天|小时|周|hours?|days?|weeks?)'
    r'|\d+\s*(?:天|小时|周)\s*(?:前|后)\s*(?:暂停|停药|恢复)', re.IGNORECASE,
)


def normalized_text(value):
    return unicodedata.normalize('NFKC', value or '').casefold()


def contains_exec_parameter(value):
    return bool(EXEC_PARAMETER.search(normalized_text(value)))


def _validate_parameter(parameter, evidence):
    values = set(NUMERIC.findall(normalized_text(parameter.value)))
    sources = [normalized_text(evidence[ref].excerpt) for ref in parameter.e_refs]
    supported = any(values and values <= set(NUMERIC.findall(source)) for source in sources)
    if not supported:
        raise OutputValidationError('prospective numeric parameter must occur in its cited E window')
    unit = normalized_text(parameter.unit).strip()
    if unit and unit not in {normalized_text('次'), 'fractions', 'fraction'}:
        marker = re.escape(unit).replace(r'\ ', r'\s*')
        if not any(all(re.search(r'(?<![\d.])' + re.escape(value) + r'\s*' + marker + r'(?![a-z])', source)
                       for value in values) for source in sources):
            raise OutputValidationError('prospective numeric parameter and unit must occur together in E')


def validate_specialty_parameters(output, evidence):
    validate_actions(output.proposed_actions, evidence)
    if isinstance(output.specialty_details, RadiationDetails):
        for plan in output.specialty_details.plans:
            if contains_exec_parameter(plan.technique) or contains_exec_parameter(plan.target):
                raise OutputValidationError('radiation technique and target must separate numeric parameters')
            for parameter in (plan.total_dose, plan.dose_per_fraction, plan.fractions):
                if parameter:
                    _validate_parameter(parameter, evidence)
    return output


def validate_actions(actions, evidence):
    for action in actions:
        prose = [action.action, action.rationale, action.procedure, *action.prerequisites, *action.alternatives, *action.risks]
        if any(contains_exec_parameter(value) for value in prose):
            raise OutputValidationError('place prospective dose, fraction and hold parameters only in structured parameters')
        if action.kind == 'systemic' and action.intent in {'consider', 'conditional'} and not action.components:
            raise OutputValidationError('systemic proposals require structured components')
        for parameter in action.parameters:
            _validate_parameter(parameter, evidence)


def validate_draft_parameters(draft, evidence):
    validate_actions(draft.actions, evidence)
    if any(not item.p_refs for item in draft.current_status):
        raise OutputValidationError('current patient status requires original P references')
    rows = [item.statement for item in draft.sequence]
    if any(contains_exec_parameter(value) for value in rows):
        raise OutputValidationError('sequence must refer to conditional actions without prescribing numeric parameters')
    return draft


def action_needs_limitation(action, evidence, clinical_as_of):
    if action.pharmacy_review_status in {'unreviewed', 'conditional'}:
        return True
    if action.kind in TREATMENT and (not action.e_refs or not action.prerequisites):
        return True
    cutoff = latest_date(clinical_as_of)
    if cutoff:
        refs = set(action.e_refs) | {ref for param in action.parameters for ref in param.e_refs}
        if any((published := latest_date(evidence[ref].publication_date)) and published > cutoff for ref in refs):
            return True
    return False


def restrict_actions(actions, evidence, clinical_as_of):
    return [action for action in actions if not action_needs_limitation(action, evidence, clinical_as_of)]


def source_observations(findings, patient):
    observations = []
    for item in findings:
        statement = normalized_text(item.statement).strip()
        if statement and any(statement in normalized_text(patient[ref]) for ref in item.p_refs):
            observations.append(item.model_copy(update={'observation_date': None, 'date_precision': 'unknown',
                                      'comparison_target': None, 'anatomical_compartment': None, 'certainty': 'reported'}))
    return observations


def publish_specialist(run, *, withheld, patient, evidence, clinical_as_of, pharmacy_coverage):
    opinion = run.opinion
    if opinion is not None:
        if withheld:
            opinion = opinion.model_copy(update={
                'assessment': [], 'evidence_uses': [], 'proposed_actions': [],
                'patient_findings': source_observations(opinion.patient_findings, patient),
                'specialty_details': type(opinion.specialty_details)(),
                'decision_gaps': [],
                'limitations': ['专科解释和行动须独立核查。病历原文见来源附录。'],
            })
        else:
            targets, checks = pharmacy_coverage
            proposals = action_statuses(list(opinion.proposed_actions), targets, checks)
            accepted = restrict_actions(proposals, evidence, clinical_as_of)
            limitations = list(opinion.limitations)
            if len(accepted) < len(proposals):
                limitations.append('部分行动的证据、执行前提或药学状态待核实。')
            # Exact radiation parameters belong to the audited Chair actions.
            specialty = opinion.specialty_details
            if isinstance(specialty, RadiationDetails):
                plans = [plan.model_copy(update={'total_dose': None, 'dose_per_fraction': None, 'fractions': None})
                         for plan in specialty.plans]
                specialty = specialty.model_copy(update={'plans': plans})
            opinion = opinion.model_copy(update={'specialty_details': specialty, 'proposed_actions': accepted, 'limitations': limitations})
    return SpecialistSection(record=SpecialistStatus(role=run.record.role, execution_status=run.record.execution_status), opinion=opinion)
