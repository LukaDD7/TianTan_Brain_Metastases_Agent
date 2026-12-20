"""V10.1 function parameters and reference vocabulary for one visible source snapshot."""
from __future__ import annotations

from copy import copy
from functools import reduce
from operator import or_
import re
from types import UnionType
from typing import Annotated, Literal, Union, get_args, get_origin

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, WithJsonSchema, create_model
from pydantic_core import PydanticUndefined
from typing_extensions import TypeAliasType

from .chair_schema import (ChairAction, ChairAdoptedAction, ChairDependency, ChairDisposition, ChairSynthesis,
                           SemanticKey, UnresolvedIssue)
from .decision import specialist_object
from .fields import (FOCUSED_JUDGMENT_ROLES, NARRATIVE_OUTPUT, NARRATIVE_SCHEMA, OUTPUT, STAGES,
                     WireModel, WireNarrative, fields_for, handoff_dump)
from .interface import finding_id
from .models import (ActionProposal, AssessmentItem, AuditFinding, ChairDraft, ChairStatus, ChairStatusAdoption,
                     ChairTimelineAdoption, ClinicalRoles, DraftRevision, DrugComponent, EvidenceQuery, EvidenceTask, MDTAction, MDTDraft,
                     MolecularEvidenceQuery, MolecularResult, PatientFinding, PharmacyCheck, PharmacyDetails, Preparation,
                     Procedure, RadiationDetails, SpecialistAssessment,
                     SpecialistDifference, SpecialistDisposition, TOOL_ARGUMENTS, TreatmentEpisode)
from .validation import MOLECULAR_RESULT_RUNTIME_FIELDS, validate_refs
from .memory.injector import AUDIT_METADATA


# These aliases are local to one answer. A descriptive key can be used before a formal ID exists.
ActionKey = Annotated[str, Field(pattern=r'^[a-z\u3400-\u9fff][a-z0-9_\-\u3400-\u9fff]{0,47}$')]
TaskRole = TypeAliasType('TaskRole', EvidenceTask.model_fields['role'].annotation)


class DistinctItemsSchema:
    def __get_pydantic_json_schema__(self, core_schema, handler):
        return handler(core_schema) | {'uniqueItems': True}


DISTINCT_ITEMS = DistinctItemsSchema()


def reject_duplicate_items(items):
    if len(items) != len(set(items)):
        raise ValueError('duplicate references; use each reference once')
    return items


def distinct_list(item):
    return Annotated[list[item], DISTINCT_ITEMS, AfterValidator(reject_duplicate_items)]


def require_assessment_source(schema):
    schema['anyOf'] = [
        {'required': ['p_refs'], 'properties': {'p_refs': {'minItems': 1}}},
        {'required': ['e_refs'], 'properties': {'e_refs': {'minItems': 1}}},
    ]


def reject_empty_vocabulary(value):
    raise ValueError('no reference is available from this source view')


MAX_WIRE_ENUM_VALUES = 900


def vocabulary(name, values):
    values = tuple(sorted(set(values)))
    # Unsatisfiable item vocabulary, while a collection may still be empty if the field permits it.
    if not values:
        scalar = Annotated[str, AfterValidator(reject_empty_vocabulary), WithJsonSchema({'not': {}})]
    elif len(values) > MAX_WIRE_ENUM_VALUES:
        wire_schema = {'type': 'string'}
        if all(re.fullmatch(r'P\d{4,}', v) for v in values):
            wire_schema['pattern'] = r'^P\d{4,}$'
        wire_schema['description'] = (
            f'Exact reference ID from this request ({len(values)} visible IDs, '
            f'{values[0]}..{values[-1]}).'
        )
        # Keep Literal[values] for strict local Pydantic validation while avoiding
        # gateway JSON Schema enum size caps (>1000 items) on the wire.
        scalar = Annotated[Literal[values], WithJsonSchema(wire_schema)]
    else:
        scalar = Literal[values]
    return TypeAliasType(name, scalar)


class RequestContract:
    """Use the same Pydantic field types for provider parameters, local intake and patches."""
    def __init__(self, stage, schema, refs, payload, *, focused=False, revision_view=None, grouped_molecular=False,
                 directed_sequence=None):
        legacy_chair = stage == 'orchestrator' and issubclass(schema, MDTDraft)
        owner = schema if legacy_chair else next((base for base in schema.__mro__ if base in STAGES.values()), None)
        if owner is None or (STAGES.get(stage) is not owner and not legacy_chair):
            raise TypeError(f"Unreviewed stage/schema pairing: {stage}, {schema.__name__}")
        self.stage = stage
        self.focused = focused
        self.specialist_role = None
        if stage == 'supplement_evidence' and payload.get('role_task') is not None:
            specialist_role = payload['role_task']
            if specialist_role in ClinicalRoles:
                self.specialist_role = specialist_role
        self.grouped_molecular = focused and stage == 'molecular_pathology' and grouped_molecular
        self.directed_sequence = stage == 'revise' and directed_sequence is not False
        self.legacy_chair = legacy_chair
        self.paths = dict(refs.by_id)
        visible = payload if revision_view is None else revision_view
        self.patient = frozenset(row['id'] for row in visible['patient_spans'])
        self.patient_text = {row['id']: row['text'] for row in visible['patient_spans'] if 'text' in row}
        self.evidence = frozenset(row['id'] for row in visible['evidence'])
        self.revision_targets = None if revision_view is None else {row['target_id'] for row in visible['items']}
        self.corpora = frozenset(row['corpus_id'] for row in payload.get('available_guidelines', []))
        self.query_providers = payload.get('available_providers', TOOL_ARGUMENTS) if stage == 'supplement_evidence' else TOOL_ARGUMENTS
        findings = (payload.get('prior_findings', payload.get('findings', []))
                    if stage in {'revise', 're_review'} else ())
        self.action_revision = refs.action_revision
        if self.action_revision is not None and (stage != 'revise' or schema is not DraftRevision):
            raise ValueError('action replacement scope belongs to a revision request')
        self.findings = ({binding.finding_id: binding.finding_index for binding in self.action_revision.bindings}
                         if self.action_revision else {finding_id(i): i for i in range(len(findings))})
        if {row['finding_id'] for row in findings} != self.findings.keys():
            raise ValueError('findings view does not match its original snapshot')
        self.resolvable_findings = refs.resolvable_findings
        if self.resolvable_findings is not None and (stage != 're_review' or not self.resolvable_findings
                                                    or not self.resolvable_findings <= self.findings.keys()):
            raise ValueError('resolvable findings must belong to this re-review request')
        self.rx = frozenset(row['id'] for row in payload.get('pharmacy_targets', []) if row['id'] in self.paths)
        shown = payload.get('upstream_opinions', [])
        visible_sources = set(attached_sources(shown))
        judgment_rows = payload.get('independent_judgments', [])
        judgment_keys = [row.get('judgment_key') for row in judgment_rows if isinstance(row, dict)]
        if len(judgment_keys) != len(judgment_rows) or any(not isinstance(key, str) for key in judgment_keys):
            raise ValueError('independent_judgments view requires string judgment keys')
        if len(judgment_keys) != len(set(judgment_keys)):
            raise ValueError('independent_judgments view contains duplicate judgment keys')
        self.judgments = frozenset(judgment_keys)
        binding = getattr(refs, 'chair_binding', payload)
        bound_judgments = binding.get('independent_judgments', [])
        self.adoptable_judgments = {
            row['judgment_key'] for row in bound_judgments
            if row.get('judgment_key') in self.judgments
            and re.fullmatch(r'specialists/[^/]+/proposed_actions/\d+',
                             self.paths.get(row.get('source_ref'), ''))
        }
        self.active_roles = {r.record.role for r in refs.specialists if r.opinion and r.record.execution_status == 'completed'
                             and refs.by_path[f'specialists/{r.record.role}'] in visible_sources}
        self.specialist = {key for key in visible_sources if key in self.paths
                           and self.paths[key].startswith('specialists/')
                           and self.paths[key].split('/')[1] in self.active_roles}
        if revision_view is not None:
            self.specialist.intersection_update(attached_sources(visible.get('upstream_opinions', visible.get('specialist_items', []))))
        self.adoptions = {'current_status': {}, 'timeline': {}}
        for run in refs.specialists:
            if run.record.role not in self.active_roles:
                continue
            for path, label in refs.by_path.items():
                if label not in self.specialist or not path.startswith(f'specialists/{run.record.role}/'):
                    continue
                value = specialist_object(run, path)
                if isinstance(value, PatientFinding) or isinstance(value, AssessmentItem) and value.p_refs:
                    self.adoptions['current_status'][label] = value
                if isinstance(value, PatientFinding):
                    self.adoptions['timeline'][label] = value
        self.audit = {key for key, path in self.paths.items() if not key.startswith('RX')
                      and (not path.startswith('specialists/') or key in visible_sources)}
        # Canonical positions belong to the original snapshot, independent of display order.
        self.originals = {}
        self.actions = {}
        for section, rows in payload.get('draft_to_revise', {}).items():
            if section not in OUTPUT[DraftRevision] or not isinstance(rows, list):
                continue
            labels = [row['target_id'] for row in rows]
            indices = refs.originals.get(section, {})
            if len(labels) != len(set(labels)) or set(labels) != indices.keys():
                raise ValueError('revision view does not match its original snapshot')
            self.originals[section] = dict(indices)
        if 'draft_to_revise' in payload:
            self.actions = {label: formal for formal, label in refs.action_labels.items()}
        self.visible_actions = (self.actions.keys() if self.revision_targets is None
                                else self.actions.keys() & self.revision_targets)
        editable_findings = (self.findings if revision_view is None
                             else {row['finding_id'] for row in visible['findings']})
        self.eligible_pharmacy_actions = payload.get('eligible_pharmacy_action_ids', [])
        memory_ids = [row['memory_id'] for row in payload.get(AUDIT_METADATA, ())]
        self.domains = {field: vocabulary(name, values) for field, name, values in (
            ('p_refs', 'PatientSource', self.patient), ('e_refs', 'ExternalSource', self.evidence),
            ('corpus_ids', 'Corpus', self.corpora), ('findings', 'OriginalFinding', editable_findings),
            ('rx', 'PharmacyTargetId', self.rx), ('s', 'SpecialistItem', self.specialist),
            ('audit', 'AuditTarget', self.audit), ('existing_action', 'OriginalAction', self.visible_actions),
            ('judgment', 'IndependentJudgment', self.judgments),
            ('adoptable_judgment', 'AdoptableProposal', self.adoptable_judgments),
            ('status_adoption', 'StatusAdoption', self.adoptions['current_status']),
            ('timeline_adoption', 'TimelineAdoption', self.adoptions['timeline']),
            ('confirmed_pharmacy_actions', 'ReviewedAction', self.eligible_pharmacy_actions),
            ('memory_overtriggered_ids', 'TriggeredAuditMemory', memory_ids))}
        self._models = {}
        self.schema = self.action_revision.wire_model(self) if self.action_revision else self._model(schema)

    def _projection_stage(self):
        return self.specialist_role or self.stage

    def validate_sources(self, value, *, check_duplicates=True):
        visible = handoff_dump(value) if isinstance(value, BaseModel) else value
        validate_refs(visible, self.patient, self.evidence, patient_text=self.patient_text,
                      check_duplicates=check_duplicates)

    def dependent_edits(self, section, indices, action_keys, *, pending_keys):
        """Only missing edits to these original dependents may be appended to the first answer."""
        targets = [label for label, index in self.originals[section].items() if index in indices]
        if self.revision_targets is not None and not set(targets) <= self.revision_targets:
            raise ValueError('The dependent items require the draft context.')
        edit_type, = get_args(self.schema.model_fields[section].annotation)
        fields = {'target_id': (vocabulary('Affected' + section.title(), targets), ...)}
        item_type = next(t for t in get_args(edit_type.model_fields['replacement'].annotation) if t is not type(None))
        if 'action_refs' in item_type.model_fields:
            keys = set(action_keys) - (self.actions.keys() - self.visible_actions)
            allowed = vocabulary('RetainedAction', keys)
            linked = list[allowed | ActionKey] if pending_keys else list[allowed]
            links = Field(min_length=1) if section == 'sequence' else Field(default_factory=list)
            item_type = create_model('Linked' + item_type.__name__, __base__=item_type, action_refs=(linked, links))
            fields['replacement'] = (item_type | None, ...)
        constrained = create_model('Dependent' + edit_type.__name__, __base__=edit_type, **fields)
        return Annotated[list[constrained], Field(min_length=len(targets), max_length=len(targets))]

    def _type(self, annotation):
        if isinstance(annotation, TypeAliasType):
            projected = self._type(annotation.__value__)
            return annotation if projected == annotation.__value__ else projected
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            return self._model(annotation)
        args = get_args(annotation)
        origin = get_origin(annotation)
        if origin is Annotated:
            return Annotated[self._type(args[0]), *args[1:]]
        if origin is list:
            return list[self._type(args[0])]
        if origin in (Union, UnionType):
            return reduce(or_, (self._type(member) for member in args))
        if origin is Literal or annotation in (str, int, bool, float, type(None)):
            return annotation
        raise TypeError('Unreviewed model-facing field type')

    def _task(self, model):
        branches = []
        for provider in self.query_providers:
            names = {'provider', 'query', 'role', 'p_refs'} | TOOL_ARGUMENTS[provider]
            fields = self._fields(model, names=names)
            fields['provider'] = (Literal[provider], ...)
            if 'role' in fields:
                fields['role'] = (TaskRole, ...)
            task = issubclass(model, EvidenceTask)
            if not task:
                query = ('本地指南检索使用简短的临床关键词。' if provider == 'guideline'
                         else '记录这次查证要回答的临床问题。')
                fields['query'] = (WireNarrative, Field(description=query))
            if provider == 'pubmed':
                fields['external_terms'] = (fields['external_terms'][0], Field(min_length=1, max_length=6))
                if not task:
                    fields['external_terms'][1].description = '选取本次要实际提交给 PubMed 的控词，至少一项。'
            elif provider == 'oncokb':
                fields['molecular'] = (self._model(MolecularEvidenceQuery), ...)
                fields['p_refs'] = (distinct_list(self.domains['p_refs']), Field(min_length=1))
            kind = 'Task' if task else 'Query'
            branches.append(create_model(provider.title() + kind, __base__=WireModel, **fields))
        return Annotated[Union[tuple(branches)], Field(discriminator='provider')]

    def _model(self, model, section=None):
        key = (model, section)
        if key not in self._models:
            allowed = fields_for(model, OUTPUT)
            bound = {'role'} if issubclass(model, SpecialistAssessment) else set()
            if any(f.is_required() and k not in allowed and k not in bound for k, f in model.model_fields.items()):
                raise TypeError(f'Missing runtime binding for a required internal field on {model.__name__}')
            if issubclass(model, EvidenceQuery):
                self._models[key] = self._task(model)
            else:
                name = section.title().replace('_', '') + 'Edit' if section else model.__name__
                created = create_model(name, __base__=WireModel, **self._fields(model, section=section))
                if (issubclass(model, AssessmentItem) and not issubclass(model, ChairStatus)
                        and not (self.focused and self._projection_stage() in FOCUSED_JUDGMENT_ROLES)):
                    created.model_config = ConfigDict(extra='forbid', json_schema_extra=require_assessment_source)
                self._models[key] = created
        return self._models[key]

    def _fields(self, model, *, section=None, names=None):
        fields = {}
        narratives = {name for base in model.__mro__ for name in NARRATIVE_OUTPUT.get(base, ())}
        if section == 'uncertainties':
            narratives.add('replacement')
        allowed = fields_for(model, OUTPUT)
        required = set()
        projection_stage = self._projection_stage()
        if self.focused and model is Preparation:
            allowed = (*allowed, 'medication_coverage')
            required.update(allowed)
        elif self.grouped_molecular and issubclass(model, SpecialistAssessment):
            allowed = tuple(name for name in allowed if name != 'specialty_details')
            required.add('assessment')
        elif self.grouped_molecular and model is PatientFinding:
            allowed = ('p_refs',)
        elif self.focused and issubclass(model, SpecialistAssessment) and projection_stage in FOCUSED_JUDGMENT_ROLES:
            duplicates = {'patient_findings'}
            required.add('assessment')
            if projection_stage == 'neurosurgery':
                duplicates.update(('specialty_details', 'evidence_uses'))
                required.update(('proposed_actions', 'decision_gaps'))
            elif projection_stage == 'radiation' or not self.evidence:
                duplicates.add('evidence_uses')
            allowed = tuple(name for name in allowed if name not in duplicates)
        elif self.focused and projection_stage == 'oncology_pharmacy':
            if issubclass(model, SpecialistAssessment):
                allowed = ('execution_status', 'specialty_details', 'decision_gaps', 'limitations')
            elif model is PharmacyDetails:
                # Safety reasoning is attached to each checked exposure, regimen or procedure.
                allowed = ('medication_coverage', 'reconciled_medications', 'checks')
                required = set(allowed)
        elif self.focused and projection_stage == 'radiation' and model is RadiationDetails:
            allowed = ('prior_irradiation',)
        elif self.focused and model is MolecularResult:
            allowed = tuple(name for name in allowed if name not in MOLECULAR_RESULT_RUNTIME_FIELDS)
            required.add('alteration')
        if self.focused and projection_stage in ClinicalRoles and not self.evidence:
            if issubclass(model, SpecialistAssessment):
                allowed = tuple(name for name in allowed if name != 'evidence_uses')
            elif model is ActionProposal:
                allowed = tuple(name for name in allowed if name != 'parameters')
        for name in allowed:
            if names is not None and name not in names:
                continue
            if name == 'directed' and not self.directed_sequence:
                continue
            field = model.model_fields[name]
            if field.alias or field.validation_alias or field.serialization_alias:
                raise TypeError(f'Unreviewed field alias on {model.__name__}.{name}')
            definition = copy(field)
            if name == 'execution_status' and projection_stage in ClinicalRoles:
                name, annotation = 'applicability', Literal['applicable', 'not_applicable']
                definition = Field(default='applicable', description='Clinical applicability of this specialty.')
            elif name in ('p_refs', 'e_refs', 'corpus_ids', 'confirmed_pharmacy_actions'):
                annotation = (distinct_list(self.domains[name]) if name in ('p_refs', 'e_refs')
                              else list[self.domains[name]])
                if name == 'p_refs' and issubclass(model, MDTAction):
                    definition = Field(min_length=1)
                if name == 'p_refs' and self.grouped_molecular and model is PatientFinding:
                    definition.description = 'Complete patient lines from one report group, including linked qualifiers and headings.'
                if name == 'e_refs' and not self.evidence and not field.is_required():
                    annotation = Annotated[annotation, Field(max_length=0)]
                elif name == 'confirmed_pharmacy_actions' and not self.eligible_pharmacy_actions:
                    annotation = Annotated[annotation, Field(max_length=0)]
                    definition.description = 'This draft has no eligible pharmacy actions. Omit this field or return [].'
                elif name in ('p_refs', 'e_refs') and (
                        self.stage == 'revise' or self.focused and projection_stage in ClinicalRoles):
                    size = len(self.patient if name == 'p_refs' else self.evidence)
                    annotation = Annotated[annotation, Field(max_length=size)]
                if (model is AssessmentItem and name == 'p_refs' and self.focused
                        and projection_stage in FOCUSED_JUDGMENT_ROLES):
                    definition = Field(min_length=1)
            elif name == 'memory_overtriggered_ids':
                annotation = distinct_list(self.domains[name])
            elif issubclass(model, TreatmentEpisode) and name == 'components':
                component = self._fields(DrugComponent)
                component['name'][1].description = 'Use one medication name as written in the cited record for this course.'
                annotation = list[create_model('EpisodeComponent', __base__=WireModel, **component)]
            elif self.focused and model is MolecularResult and name == 'result_status':
                annotation = Literal['positive', 'negative', 'pending', 'not_documented', 'not_performed',
                                     'uncertain', 'unavailable']
                definition.description = 'Distinguish documented results, explicit non-performance, and absence of documentation.'
            elif self.focused and projection_stage == 'molecular_pathology' and model is PatientFinding and name == 'statement':
                annotation = WireNarrative | None
                definition = Field(default=None, description='Sourced clinical observation. Omit to retain the complete original text of the cited report lines.')
            elif name == 'actions' and issubclass(model, ChairSynthesis):
                action = self._model(ChairAction)
                if self.adoptable_judgments:
                    action = action | self._model(ChairAdoptedAction)
                annotation = list[action]
            elif name == 'adopt_judgment_key' and issubclass(model, ChairAdoptedAction):
                annotation = self.domains['adoptable_judgment']
                definition = Field(description='Directly adopt the entire existing proposal with this judgment key.')
            elif name == 'judgment_key' and issubclass(model, ChairDisposition):
                annotation = self.domains['judgment']
                definition = Field(description='Exact judgment key from independent_judgments in this request.')
            elif name == 'related_judgment_keys' and issubclass(model, ChairDisposition):
                annotation = list[self.domains['judgment']]
                definition.description = '仅在 difference 有正文时填写其他涉事专科的判断键，否则留空。'
            elif name == 'after' and issubclass(model, ChairDependency) or name == 'action_keys' and issubclass(model, UnresolvedIssue):
                annotation = list[SemanticKey]
            elif issubclass(model, DraftRevision) and get_origin(field.annotation) is list and 'finding_indices' not in name:
                item = get_args(field.annotation)[0]
                annotation = list[self._model(item, section=name)]
            elif section == 'current_status' and name == 'replacement':
                annotation = self._model(ChairStatus) | None
            elif section and name == 'index':
                name = 'target_id'
                targets = set(self.originals.get(section, ()))
                if self.revision_targets is not None:
                    targets &= self.revision_targets
                annotation = vocabulary(section.title().replace('_','') + 'Target', targets) | None
                definition = Field(description='Reference attached to the original item. Use null to append.')
            elif name in ('finding_indices', 'no_action_reason_finding_indices', 'resolved_prior_findings'):
                name = {'resolved_prior_findings':'resolved_finding_ids'}.get(name, name.replace('indices', 'ids'))
                if name == 'resolved_finding_ids' and self.resolvable_findings is not None:
                    annotation = distinct_list(vocabulary('ResolvableFinding', self.resolvable_findings))
                    definition = Field(default_factory=list, max_length=len(self.resolvable_findings))
                else:
                    annotation = list[self.domains['findings']]
                definition.description = 'Distinct references attached to the original findings.'
            elif issubclass(model, MDTAction) and name == 'action_id':
                name, annotation = 'action_key', ActionKey | None
                definition = Field(default=None, description='Optional short semantic key for links in this submission.')
            elif issubclass(model, SpecialistDifference) and name == 'roles':
                annotation = list[vocabulary('CompletedSpecialty', self.active_roles)]
            elif name == 'action_ids':
                name = 'action_refs'
                element = (self.domains['existing_action'] | ActionKey) if self.actions else ActionKey
                annotation = list[element]
                definition.description = 'References to original actions or semantic keys from this answer.'
            elif issubclass(model, ActionProposal) and name == 'procedure':
                annotation = self._model(Procedure) | None
            elif name == 'source_ref' and issubclass(model, (ChairStatusAdoption, ChairTimelineAdoption)):
                domain = 'status_adoption' if issubclass(model, ChairStatusAdoption) else 'timeline_adoption'
                annotation = self.domains[domain]
                definition.description = 'Exact S reference attached to a visible, type-compatible original item.'
            elif name == 'target' and issubclass(model, (AuditFinding, PharmacyCheck, SpecialistDisposition)):
                domain = 'audit' if issubclass(model, AuditFinding) else 'rx' if issubclass(model, PharmacyCheck) else 's'
                annotation = self.domains[domain]
                definition.description = 'Exact reference supplied alongside the corresponding item.'
            else:
                annotation = self._type(field.annotation)
            if name in required:
                definition.default = PydanticUndefined
                definition.default_factory = None
                if name == 'medication_coverage':
                    annotation = next(kind for kind in get_args(annotation) if kind is not type(None))
                elif name == 'assessment':
                    definition.description = 'Distinct, sourced clinical judgments for an applicable assessment.'
            if not self.legacy_chair and name in narratives:
                definition.metadata = [*definition.metadata, NARRATIVE_SCHEMA]
            fields[name] = (annotation, definition)
        return fields


def attached_sources(value):
    if isinstance(value, dict):
        if 'source_id' in value:
            yield value['source_id']
        for child in value.values():
            yield from attached_sources(child)
    elif isinstance(value, list):
        for child in value:
            yield from attached_sources(child)
