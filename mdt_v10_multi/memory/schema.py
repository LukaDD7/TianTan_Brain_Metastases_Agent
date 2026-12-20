from __future__ import annotations

from typing import Annotated, Literal, get_args

from pydantic import Field, StrictBool, model_validator

from mdt_v10.models import StrictModel

from ..models import AuditFinding, ClinicalSafetyDomain, NonEmpty

MemoryRole = Literal['imaging', 'primary_oncology', 'molecular_pathology', 'neurosurgery',
                     'radiation', 'oncology_pharmacy', 'orchestrator']
MEMORY_ROLES = get_args(MemoryRole)
MemoryMode = Literal['none', 'audit_memory', 'naive_case_rag']
AuditCategory = AuditFinding.model_fields['category'].annotation
SHA256 = Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]
MemoryID = Annotated[str, Field(pattern=r'^MEM-[A-Z]+-[0-9]{3}$')]


class TriggerPattern(StrictModel):
    clinical_tags: list[NonEmpty]
    keywords_any: list[NonEmpty]
    min_tag_matches: int = Field(default=1, ge=1)

    @model_validator(mode='after')
    def usable(self):
        if not (self.clinical_tags or self.keywords_any):
            raise ValueError('a trigger requires a clinical tag or keyword')
        if self.clinical_tags and len(set(self.clinical_tags)) < self.min_tag_matches:
            raise ValueError('min_tag_matches exceeds the number of distinct clinical tags')
        return self


class MemoryCandidate(StrictModel):
    trigger_pattern: TriggerPattern
    check_directive: NonEmpty
    evidence_requirement: NonEmpty


ConsolidationAction = Literal['KEEP', 'MERGE', 'ADD']


class ConsolidationProposal(StrictModel):
    action: ConsolidationAction
    target_memory_id: MemoryID | None = None
    candidate: MemoryCandidate | None = None

    @model_validator(mode='after')
    def check_payload(self):
        if self.action == 'KEEP':
            if self.target_memory_id is None:
                raise ValueError('KEEP requires target_memory_id')
        elif self.action == 'MERGE':
            if self.target_memory_id is None or self.candidate is None:
                raise ValueError('MERGE requires target_memory_id and candidate')
        elif self.action == 'ADD':
            if self.candidate is None or self.target_memory_id is not None:
                raise ValueError('ADD requires candidate and no target_memory_id')
        return self


class SourceLineage(StrictModel):
    distilled_from_split: Literal['DEV_EVOLUTION']
    supporting_run_hashes: list[SHA256] = Field(min_length=1)
    supporting_finding_count: int = Field(ge=1)
    ebm_guardrail_passed: Literal[True]
    human_reviewed: bool = False

    @model_validator(mode='after')
    def consistent_support(self):
        if (len(set(self.supporting_run_hashes)) != len(self.supporting_run_hashes)
                or len(self.supporting_run_hashes) > self.supporting_finding_count):
            raise ValueError('run hashes must be distinct and supported by the finding count')
        return self


class AuditMemoryEntry(MemoryCandidate):
    memory_id: MemoryID
    target_role: MemoryRole
    audit_error_category: AuditCategory
    clinical_safety_domains: list[ClinicalSafetyDomain] = Field(default_factory=list)
    source_lineage: SourceLineage


class FrozenMemoryPack(StrictModel):
    pack_version: NonEmpty
    evolution_round: int = Field(ge=0)
    parent_pack_sha256: SHA256 | None
    frozen: StrictBool
    dev_case_sha256s: list[SHA256]
    entries: list[AuditMemoryEntry]
    pack_sha256: SHA256
