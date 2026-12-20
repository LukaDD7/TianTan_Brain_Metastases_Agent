"""Reviewed canonical inputs to the wire adapters. Extending storage never grants visibility."""
from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath
import re
from typing import Annotated

from pydantic import BaseModel

from mdt_v10.models import EvidenceItem, StrictModel
from . import models as m
from .chair_schema import (ChairAction, ChairAdoptedAction, ChairDependency, ChairDisposition, ChairSynthesis,
                           ChairMedicationIntent, OverallAssessment, UnresolvedIssue)
from .pharmacy import MedicationReport, PharmacyTarget
from .memory.injector import AUDIT_METADATA, CASE_RAG, CHECKLIST


class WireModel(StrictModel):
    """A request-local output or patch, eligible for V10.1 function calling."""


def _omit_nonblank_keywords(schema):
    if schema.get('type') == 'string' and schema.get('minLength') == 1 and schema.get('pattern') == r'\S':
        del schema['minLength'], schema['pattern']
    for branch in schema.get('anyOf', ()):
        _omit_nonblank_keywords(branch)
    if isinstance(schema.get('items'), dict):
        _omit_nonblank_keywords(schema['items'])


class NarrativeSchema:
    """Render reviewed prose on the wire while retaining the runtime annotation."""

    def __get_pydantic_json_schema__(self, core_schema, handler):
        schema = handler(core_schema)
        _omit_nonblank_keywords(schema)
        return schema


NARRATIVE_SCHEMA = NarrativeSchema()
WireNarrative = Annotated[m.NonEmpty, NARRATIVE_SCHEMA]


TIMING = ('observation_date', 'date_precision')
FINDING = (*TIMING, 'statement', 'p_refs', 'anatomical_compartment', 'certainty', 'comparison_target')
ASSESSMENT = ('statement', 'p_refs', 'e_refs')
GAP = ('missing_information', 'why_it_matters', 'how_to_obtain', 'responsible_specialty', 'decision_branch')
ACTION = ('action', 'rationale', 'kind', 'intent', 'priority', 'prerequisites', 'risks', 'alternatives',
          'p_refs', 'e_refs', 'components', 'procedure', 'pharmacy_conditions', 'parameters')
SPECIALTY = ('execution_status', 'assessment', 'patient_findings', 'evidence_uses', 'proposed_actions',
             'decision_gaps', 'limitations', 'specialty_details')
SECTIONS = ('current_status', 'timeline', 'actions', 'sequence', 'specialist_differences',
            'specialist_dispositions', 'decision_gaps', 'uncertainties', 'no_action_reason')

# Keys are model types, including the origin of parameterized DraftEdit models.
# Names on the right are canonical destinations, before RequestContract assigns wire aliases.
OUTPUT = {
    m.PatientFinding: FINDING,
    m.ImagingLesion: (*FINDING, 'location', 'size_as_reported', 'imaging_appearance'),
    m.MolecularResult: (*FINDING, 'alteration', 'specimen', 'assay', 'result_status', 'status_excerpt'),
    m.AssessmentItem: ASSESSMENT,
    m.EvidenceUse: ('claim', 'e_refs', 'population_match', 'disease_compartment', 'treatment_line', 'endpoint', 'limitations'),
    m.DrugComponent: ('name', 'route', 'formulation'),
    m.MedicationUse: ('component', 'status', 'actual_use', 'p_refs', 'event_date', 'historical_relevance'),
    m.ReconciledMedication: ('component', 'status', 'actual_use', 'p_refs', 'event_date', 'historical_relevance', 'entry_kind'),
    m.EvidenceParameter: ('name', 'value', 'unit', 'e_refs', 'conditions'),
    m.ActionProposal: ACTION, m.Procedure: ('name', 'pharmacy_risk'), m.DecisionGap: GAP,
    m.ImagingDetails: ('lesions',),
    m.TreatmentEpisode: ('p_refs', 'components', 'responses', 'treatment_line', 'administration_dates_as_reported', 'stop_reason'),
    m.OncologyDetails: ('cancer_type', 'episodes', 'actual_medications'), m.MolecularDetails: ('results',),
    m.NeurosurgeryDetails: ('procedure_goals', 'urgency', 'operative_conditions_and_risks'),
    m.RadiationPlan: ('technique', 'target', 'p_refs', 'e_refs', 'total_dose', 'dose_per_fraction', 'fractions'),
    m.RadiationDetails: ('prior_irradiation', 'plans'),
    m.PharmacyCheck: ('target', 'target_note', 'status', 'assessment', 'p_refs', 'e_refs', 'support_excerpt'),
    m.MedicationCoverageReview: ('status', 'statement', 'p_refs'),
    m.PharmacyDetails: ('reconciled_medications', 'checks', 'interactions', 'perioperative_conditions', 'monitoring'),
    **dict.fromkeys((m.ImagingAssessment, m.OncologyAssessment, m.MolecularAssessment,
                     m.NeurosurgeryAssessment, m.RadiationAssessment, m.PharmacyAssessment), SPECIALTY),
    m.EvidenceQuery: ('query', 'provider', 'corpus_ids', 'external_terms', 'fallback_terms',
                      'fallback_purpose', 'molecular', 'p_refs'),
    m.EvidencePlan: ('queries',),
    m.EvidenceTask: ('role', 'query', 'provider', 'corpus_ids', 'external_terms', 'fallback_terms',
                     'fallback_purpose', 'molecular', 'p_refs'),
    m.MolecularEvidenceQuery: ('gene', 'alteration', 'tumor_type', 'partner'),
    m.Preparation: ('patient_findings', 'actual_medications', 'decision_gaps', 'evidence_tasks', 'limitations'),
    m.SpecialistDifference: (*ASSESSMENT, 'roles'), m.SpecialistDisposition: (*ASSESSMENT, 'target', 'disposition'),
    OverallAssessment: ('statement', 'p_refs', 'e_refs'),
    ChairDisposition: ('judgment_key', 'disposition', 'rationale', 'difference', 'related_judgment_keys', 'p_refs', 'e_refs'),
    ChairDependency: ('after', 'condition', 'p_refs', 'e_refs'),
    ChairMedicationIntent: ('name',),
    ChairAction: ('action_key', 'action', 'rationale', 'kind', 'intent', 'priority',
                  'prerequisites', 'risks', 'alternatives', 'dependency', 'components',
                  'procedure', 'p_refs', 'e_refs'),
    ChairAdoptedAction: ('action_key', 'adopt_judgment_key', 'dependency'),
    UnresolvedIssue: ('missing_information', 'why_it_matters', 'how_to_obtain', 'responsible_specialty',
                      'decision_branch', 'action_keys'),
    ChairSynthesis: ('overall_assessment', 'specialist_dispositions', 'actions', 'unresolved_issues', 'no_action_reason'),
    m.ChairStatusAdoption: ('source_ref',), m.ChairTimelineAdoption: ('source_ref',),
    m.MDTAction: (*ACTION, 'action_id', 'pharmacy_change'), m.SequenceStep: (*ASSESSMENT, 'action_ids', 'directed'),
    m.MDTDecisionGap: (*GAP, 'action_ids'), m.MDTDraft: SECTIONS, m.ChairDraft: SECTIONS,
    m.DraftEdit: ('index', 'replacement', 'reason', 'finding_indices'),
    m.DraftRevision: (*SECTIONS, 'no_action_reason_finding_indices'),
    m.AuditFinding: ('severity', 'category', 'clinical_safety_domain', 'target', 'description', 'p_refs', 'e_refs',
                     'required_change', 'repairable_with_current_sources', 'scope'),
    m.AuditorOutput: ('findings', 'confirmed_pharmacy_actions'),
    m.ReReviewOutput: ('findings', 'confirmed_pharmacy_actions', 'resolved_prior_findings'),
    m.MemoryAuditorOutput: ('findings', 'confirmed_pharmacy_actions', 'memory_overtriggered_ids'),
    m.MemoryReReviewOutput: ('findings', 'confirmed_pharmacy_actions', 'resolved_prior_findings',
                             'memory_overtriggered_ids'),
    m.PharmacyDeltaOutput: ('checks',),
}

# Reviewed prose fields with local nonblank validation. Keep exact identities, quoted passages,
# search terms and clinical parameter values on their existing wire contracts.
NARRATIVE_OUTPUT = {
    m.PatientFinding: ('statement',),
    m.ImagingLesion: ('location', 'imaging_appearance'),
    m.AssessmentItem: ('statement',),
    m.EvidenceUse: ('claim', 'population_match'),
    m.DrugComponent: ('name',),
    m.MedicationUse: ('actual_use', 'historical_relevance'),
    m.EvidenceParameter: ('conditions',),
    m.ActionProposal: ('action', 'rationale', 'pharmacy_conditions'),
    m.Procedure: ('name',),
    m.DecisionGap: GAP,
    m.PharmacyCheck: ('assessment', 'target_note'),
    m.MedicationCoverageReview: ('statement',),
    m.EvidenceTask: ('fallback_purpose',),
    m.MDTAction: ('pharmacy_change',),
    m.MDTDraft: ('no_action_reason',),
    m.DraftRevision: ('no_action_reason',),
    m.DraftEdit: ('reason',),
    m.AuditFinding: ('description', 'required_change'),
}

# Context can include recorded clinical status and review conclusions. LocalReferences
# replaces canonical link values with the handles on the objects in the current view.
HANDOFF = {
    **OUTPUT,
    m.Preparation: (*OUTPUT[m.Preparation], 'medication_coverage'),
    m.PharmacyDetails: (*OUTPUT[m.PharmacyDetails], 'medication_coverage'),
    **{model: (*SPECIALTY, 'role') for model in m.SPECIALTY_MODELS.values()},
    m.ActionProposal: (*ACTION, 'pharmacy_procedure', 'pharmacy_review_status'),
    m.DraftAssessment: (*ASSESSMENT, 'source_status'),
    **{model: (*OUTPUT[model], 'source_status')
       for model in (m.SpecialistDifference, m.SpecialistDisposition, m.SequenceStep)},
    m.MDTAction: (*OUTPUT[m.MDTAction], 'pharmacy_procedure', 'pharmacy_review_status', 'pharmacy_match',
                  'source_status'),
    m.PharmacyMatch: ('check_targets', 'status'),
    PharmacyTarget: ('kind', 'context', 'components', 'procedure', 'procedure_safety', 'regimen', 'parameters',
                     'pharmacy_conditions', 'prerequisites', 'p_refs', 'medication_reports'),
    MedicationReport: ('role', 'medication'),
    EvidenceItem: ('source_type', 'title', 'locator', 'excerpt', 'publication_date', 'id'),
}

STAGES = {'prepare': m.Preparation, 'supplement_evidence': m.EvidencePlan, **m.SPECIALTY_MODELS, 'pharmacy_delta': m.PharmacyDeltaOutput,
          'orchestrator': ChairSynthesis, 'revise': m.DraftRevision,
          'evidence_auditor': m.AuditorOutput, 're_review': m.ReReviewOutput}

FOCUSED_JUDGMENT_ROLES = frozenset({'neurosurgery', 'primary_oncology', 'radiation'})

SOURCES = ('clinical_as_of', 'knowledge_cutoff', 'patient_spans', 'evidence')
OPINION_INPUT = (*SOURCES, 'role', 'upstream_isolated_items', 'prepared', 'upstream_opinions', 'retrieval_coverage',
                 CHECKLIST, CASE_RAG)
CHAIR_INPUT = (*SOURCES, 'prepared', 'prepare_limitations', 'synthesis_mode', 'missing_opinions',
               'upstream_opinions', 'independent_judgments', 'pharmacy_checks', 'pharmacy_targets',
               'upstream_isolated_items', 'medication_exposure_note')
AUDIT_INPUT = (*SOURCES, 'draft', 'upstream_isolated_items', 'upstream_opinions', 'source_opinion_targets',
               'eligible_pharmacy_action_ids', 'corrected_assertions_repeated_in_decision', 'pharmacy_targets',
               'pharmacy_checks')
SCOPED_REVISION_INPUT = (*SOURCES, 'draft_to_revise', 'findings', 'pharmacy_checks')
SCOPED_RE_REVIEW_INPUT = (*AUDIT_INPUT, 'prior_findings', 'revision_edits', 'draft_sha256', 'prior_draft_sha256',
                          'prior_review', 'draft_defaults', 'carried_review_findings', AUDIT_METADATA)
PROMPT_FIELDS = {
    'supplement_evidence': (*SOURCES, 'available_guidelines', 'available_providers', 'role_task',
                            'retrieval_coverage', 'prepared', 'upstream_opinions', 'draft',
                            'pharmacy_targets', 'pharmacy_checks', 'clinical_questions', 'findings'),
    'prepare': (*SOURCES, 'available_guidelines'), **dict.fromkeys(m.ClinicalRoles, OPINION_INPUT),
    'oncology_pharmacy': (*OPINION_INPUT, 'pharmacy_targets'),
    'pharmacy_delta': (*SOURCES, 'pharmacy_targets', 'prior_pharmacy_targets', 'draft_actions', 'upstream_opinions'),
    'orchestrator': (*CHAIR_INPUT, CHECKLIST, CASE_RAG), 'revise': (*CHAIR_INPUT, 'draft_to_revise', 'findings', 'revision_focus', 'historical_input'),
    'evidence_auditor': (*AUDIT_INPUT, AUDIT_METADATA),
    're_review': (*AUDIT_INPUT, 'prior_findings', 'prior_draft', 'revision_edits',
                  'prior_pharmacy_targets', 'prior_pharmacy_checks', 'carried_review_findings', AUDIT_METADATA),
}


def fields_for(model, catalog):
    owner = next((base for base in model.__mro__ if base in catalog), None)
    if owner is None:
        raise TypeError(f'Unreviewed model-facing type: {model.__name__}')
    names = catalog[owner]
    missing = set(names) - model.model_fields.keys()
    if missing:
        raise TypeError(f'Missing runtime mapping in {model.__name__}: {sorted(missing)}')
    return names


def _include(value):
    if isinstance(value, BaseModel):
        return {name: _include(getattr(value, name)) for name in fields_for(type(value), HANDOFF)}
    if isinstance(value, list):
        return {i: _include(child) for i, child in enumerate(value)}
    if value is None or isinstance(value, (str, bool, int, float)):
        return True
    raise TypeError('Unreviewed handoff value type')


def handoff_dump(value, **options):
    return value.model_dump(mode='json', by_alias=False, include=_include(value), **options)


def evidence_handoff(item):
    row = handoff_dump(item, exclude_none=True)
    locator = item.locator
    if item.source_type == 'guideline' and (PurePosixPath(locator).is_absolute() or PureWindowsPath(locator).is_absolute()):
        # Keep the registered document and exact read window visible. The filesystem
        # location belongs to the canonical evidence receipt on the research host.
        window = re.search(
            r'#L\d+-L\d+(?:;(?:chars|matched_chars|paragraph_chars)=\d+:\d+|;paragraph_coverage=(?:complete|partial)'
            r'|;pdf_page=\d+|;excerpt_chars=\d+:\d+/\d+)*\Z', locator)
        row['locator'] = item.id + (window.group() if window else '')
    return row


def rows_with_label(value, field):
    if isinstance(value, list):
        for item in value:
            yield from rows_with_label(item, field)
    elif isinstance(value, dict):
        if field in value:
            yield value[field], value
        for item in value.values():
            yield from rows_with_label(item, field)


def evidence_planner_view(payload):
    """Keep retrieval questions and source locators in the planning request."""
    def select(row, fields):
        return {field: row[field] for field in fields if field in row}

    def actions_and_gaps(section, action_field):
        action_fields = ('target_id', 'action', 'kind', 'intent', 'components', 'procedure', 'p_refs', 'e_refs')
        return {action_field: [select(row, action_fields) for row in section.get(action_field, ())],
                'decision_gaps': section.get('decision_gaps', [])}

    view = select(payload, ('clinical_as_of', 'knowledge_cutoff', 'patient_spans', 'draft_sha256', 'clinical_questions'))
    if findings := payload.get('findings'):
        targets = dict(rows_with_label(payload.get('upstream_opinions', []), 'source_id'))
        targets.update(rows_with_label(payload.get('draft', {}), 'target_id'))
        view['findings'] = [
            {**row, 'affected_item': targets[row['target']]} if row['target'] in targets else row
            for row in findings
        ]
    view['evidence'] = [select(item, ('id', 'source_type', 'title', 'locator', 'publication_date'))
                        for item in payload['evidence']]
    if 'prepared' in payload:
        view['prepared'] = {'decision_gaps': payload['prepared'].get('decision_gaps', [])}
    if 'upstream_opinions' in payload:
        view['upstream_opinions'] = [
            {**select(record, ('role', 'execution_status')),
             'opinion': actions_and_gaps(record['opinion'], 'proposed_actions') if record['opinion'] else None}
            for record in payload['upstream_opinions']
        ]
    if 'draft' in payload:
        view['draft'] = actions_and_gaps(payload['draft'], 'actions')
    if 'pharmacy_targets' in payload:
        view['pharmacy_targets'] = [select(row, ('id', 'kind', 'context', 'components', 'procedure',
                                                'procedure_safety', 'action_ref', 'p_refs'))
                                    for row in payload['pharmacy_targets']]
    if 'pharmacy_checks' in payload:
        view['pharmacy_checks'] = [select(row, ('target', 'status', 'target_note', 'e_refs'))
                                  for row in payload['pharmacy_checks']]
    return view
