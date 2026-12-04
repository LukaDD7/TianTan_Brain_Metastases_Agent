"""Request-local Chair semantics without canonical storage or execution fields."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from .models import DrugComponent, NonEmpty, Procedure, StrictModel

SemanticKey = Annotated[str, Field(pattern=r'^[a-z\u3400-\u9fff][a-z0-9_\-\u3400-\u9fff]{0,47}$')]
JudgmentKey = Annotated[str, Field(pattern=r'^(?:J[0-9]{3,}|[a-z][a-z0-9_\-]{0,47})$')]
SpecialistRef = Annotated[str, Field(pattern=r'^S[0-9]{3,}$')]


class OverallAssessment(StrictModel):
    statement: NonEmpty | None
    basis_refs: list[SpecialistRef]

    @model_validator(mode='after')
    def adoption_has_one_exact_source(self):
        if self.statement is None and len(self.basis_refs) != 1:
            raise ValueError('exact adoption requires exactly one S basis reference')
        if self.statement is not None and not self.basis_refs:
            raise ValueError('new overall synthesis requires an S basis reference')
        return self


class ChairDisposition(StrictModel):
    judgment_key: JudgmentKey
    disposition: Literal['adopt', 'conditional', 'correct', 'decline', 'no_effect']
    rationale: NonEmpty
    basis_refs: list[SpecialistRef] = Field(default_factory=list)
    difference: NonEmpty | None = None
    related_judgment_keys: list[JudgmentKey] = Field(default_factory=list)

    @model_validator(mode='after')
    def correction_and_difference_have_support(self):
        if self.disposition == 'correct' and not self.basis_refs:
            raise ValueError('correct requires an explicit S basis reference')
        if self.difference is not None and not self.related_judgment_keys:
            raise ValueError('difference requires related_judgment_keys')
        if self.difference is None and self.related_judgment_keys:
            raise ValueError('related_judgment_keys requires difference')
        return self


class ChairParameter(StrictModel):
    name: NonEmpty
    value: NonEmpty
    unit: str | None = None
    conditions: list[NonEmpty] = Field(min_length=1)
    basis_refs: list[SpecialistRef] = Field(min_length=1)


class ChairAction(StrictModel):
    action_key: SemanticKey
    action: NonEmpty
    rationale: NonEmpty
    kind: Literal['testing', 'followup', 'surgery', 'radiation', 'systemic', 'supportive', 'perioperative', 'urgent']
    intent: Literal['consider', 'conditional', 'defer', 'avoid']
    priority: Literal['preferred', 'alternative', 'supporting'] = 'supporting'
    basis_refs: list[SpecialistRef]
    prerequisites: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    alternatives: list[str] = Field(default_factory=list)
    depends_on: list[SemanticKey] = Field(default_factory=list)
    coordination: NonEmpty | None = None
    components: list[DrugComponent] = Field(default_factory=list)
    procedure: Procedure | None = None
    pharmacy_conditions: list[NonEmpty] = Field(default_factory=list)
    parameters: list[ChairParameter] = Field(default_factory=list)
    pharmacy_change: NonEmpty | None = None

    @model_validator(mode='after')
    def dependency_has_coordination(self):
        if self.depends_on and self.coordination is None:
            raise ValueError('depends_on requires coordination')
        return self


class UnresolvedIssue(StrictModel):
    missing_information: NonEmpty
    why_it_matters: NonEmpty
    how_to_obtain: NonEmpty
    responsible_specialty: NonEmpty
    decision_branch: NonEmpty
    action_keys: list[SemanticKey] = Field(default_factory=list)


class ChairSynthesis(StrictModel):
    overall_assessment: OverallAssessment
    specialist_dispositions: list[ChairDisposition]
    actions: list[ChairAction]
    unresolved_issues: list[UnresolvedIssue]
    no_action_reason: NonEmpty | None

    @model_validator(mode='after')
    def decision_has_action_or_explicit_reason(self):
        if self.actions and self.no_action_reason is not None:
            raise ValueError('no_action_reason must be null when actions are present')
        if not self.actions and self.no_action_reason is None:
            raise ValueError('empty actions requires an explicit no_action_reason')
        return self


ActionParameter = ChairParameter
Action = ChairAction
Disposition = ChairDisposition
SpecialistDisposition = ChairDisposition
