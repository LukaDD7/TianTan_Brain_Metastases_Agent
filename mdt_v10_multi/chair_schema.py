"""Request-local Chair semantics without canonical storage or execution fields."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from .models import DrugComponent, NonEmpty, StrictModel

SemanticKey = Annotated[str, Field(pattern=r'^[a-z\u3400-\u9fff][a-z0-9_\-\u3400-\u9fff]{0,47}$')]
JudgmentKey = Annotated[str, Field(pattern=r'^(?:J[0-9]{3,}|[a-z][a-z0-9_\-]{0,47})$')]


class OverallAssessment(StrictModel):
    statement: NonEmpty


class ChairDisposition(StrictModel):
    judgment_key: JudgmentKey
    disposition: Literal['adopt', 'conditional', 'correct', 'decline', 'no_effect']
    rationale: NonEmpty
    difference: NonEmpty | None = None
    related_judgment_keys: list[JudgmentKey] = Field(default_factory=list)

    @model_validator(mode='after')
    def difference_has_participants(self):
        if self.difference is not None and not self.related_judgment_keys:
            raise ValueError('difference requires related_judgment_keys')
        if self.difference is None and self.related_judgment_keys:
            raise ValueError('related_judgment_keys requires difference')
        return self


class CoordinatedAction(StrictModel):
    action_key: SemanticKey
    depends_on: list[SemanticKey] = Field(default_factory=list)
    coordination: NonEmpty | None = None

    @model_validator(mode='after')
    def dependency_has_coordination(self):
        if self.depends_on and self.coordination is None:
            raise ValueError('depends_on requires coordination')
        return self


class ChairAction(CoordinatedAction):
    action: NonEmpty
    rationale: NonEmpty
    kind: Literal['testing', 'followup', 'surgery', 'radiation', 'systemic', 'supportive', 'perioperative', 'urgent']
    intent: Literal['consider', 'conditional', 'defer', 'avoid']
    priority: Literal['preferred', 'alternative', 'supporting'] = 'supporting'
    prerequisites: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    alternatives: list[str] = Field(default_factory=list)
    components: list[DrugComponent] = Field(default_factory=list)
    procedure: NonEmpty | None = None


class ChairAdoptedAction(CoordinatedAction):
    adopt_judgment_key: JudgmentKey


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
    actions: list[ChairAction | ChairAdoptedAction]
    unresolved_issues: list[UnresolvedIssue]
    no_action_reason: NonEmpty | None

    @model_validator(mode='after')
    def decision_has_action_or_explicit_reason(self):
        if self.actions and self.no_action_reason is not None:
            raise ValueError('no_action_reason must be null when actions are present')
        if not self.actions and self.no_action_reason is None:
            raise ValueError('empty actions requires an explicit no_action_reason')
        return self


Action = ChairAction
Disposition = ChairDisposition
SpecialistDisposition = ChairDisposition
