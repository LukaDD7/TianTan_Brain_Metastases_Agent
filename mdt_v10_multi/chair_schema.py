"""Request-local Chair semantics without canonical storage or execution fields."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, WithJsonSchema, model_validator

from .models import ERef, NonEmpty, PRef, StrictModel

SemanticKey = Annotated[str, Field(pattern=r'^[a-z\u3400-\u9fff][a-z0-9_\-\u3400-\u9fff]{0,47}$')]
JudgmentKey = Annotated[str, Field(pattern=r'^(?:J[0-9]{3,}|[a-z][a-z0-9_\-]{0,47})$')]
# Keep local nonblank validation. The gateway receives the semantic description without a regex.
ChairNarrative = Annotated[NonEmpty, WithJsonSchema({'type': 'string'})]


class OverallAssessment(StrictModel):
    statement: ChairNarrative = Field(description='综合当前病例状态和影响决策的主要依据。')
    p_refs: list[PRef] = Field(default_factory=list, description='直接支持本段病例综合的原始病历资料。')
    e_refs: list[ERef] = Field(default_factory=list, description='本段确有外部证据解释时，引用直接支持的证据。')


class ChairDisposition(StrictModel):
    judgment_key: JudgmentKey
    disposition: Literal['adopt', 'conditional', 'correct', 'decline', 'no_effect']
    rationale: ChairNarrative = Field(description='说明接受、修正或暂缓该专科判断的病例理由。')
    difference: ChairNarrative | None = Field(default=None, description='有实质跨科分歧时说明差异。存在关联判断键时填写。')
    related_judgment_keys: list[JudgmentKey] = Field(default_factory=list)
    p_refs: list[PRef] = Field(default_factory=list, description='支持新增病例判断的 P。')
    e_refs: list[ERef] = Field(default_factory=list, description='支持新增证据判断的 E。')

    @model_validator(mode='after')
    def difference_has_participants(self):
        if self.difference is not None and not self.related_judgment_keys:
            raise ValueError('difference requires related_judgment_keys')
        if self.difference is None and self.related_judgment_keys:
            raise ValueError('related_judgment_keys requires difference')
        return self


class CoordinationEvidence(StrictModel):
    p_refs: list[PRef] = Field(default_factory=list)
    e_refs: list[ERef] = Field(default_factory=list)


class CoordinatedAction(StrictModel):
    action_key: SemanticKey
    depends_on: list[SemanticKey] = Field(default_factory=list, description='只列决定本行动启动或切换的行动键，并同时填写 coordination。可并行事项不建立依赖。')
    coordination: ChairNarrative | None = Field(default=None, description='用一句临床正文说明前置结果如何影响下一步。')
    coordination_evidence: CoordinationEvidence | None = None

    @model_validator(mode='after')
    def dependency_has_coordination(self):
        if self.depends_on and self.coordination is None:
            raise ValueError('depends_on requires coordination. Describe in one clinical sentence how the '
                             'prerequisite result affects the next action.')
        return self


class ChairMedicationIntent(StrictModel):
    name: ChairNarrative = Field(description='拟议成分的完整通用名或病历中的完整名称，供药学核对。')


class ChairAction(CoordinatedAction):
    action: ChairNarrative = Field(description='面向医生的管理建议，可写信息获取、评估、条件性治疗、备选或暂缓。注明对象及分支。')
    rationale: ChairNarrative = Field(description='说明本病例为何考虑这项行动。')
    kind: Literal['testing', 'followup', 'surgery', 'radiation', 'systemic', 'supportive', 'perioperative', 'urgent']
    intent: Literal['consider', 'conditional', 'defer', 'avoid']
    priority: Literal['preferred', 'alternative', 'supporting'] = 'supporting'
    prerequisites: list[str] = Field(default_factory=list, description='本行动所涉成分、途径或操作各自需要满足的临床及药学条件。')
    risks: list[str] = Field(default_factory=list)
    alternatives: list[str] = Field(default_factory=list)
    components: list[ChairMedicationIntent] = Field(default_factory=list)
    procedure: ChairNarrative | None = Field(default=None, description='填写所讨论的操作名称。靶区、侧别或实施资格尚待确认时，在 prerequisites 交代如何确定。')
    p_refs: list[PRef] = Field(default_factory=list, description='支持本病例采取此行动的 P。')
    e_refs: list[ERef] = Field(default_factory=list, description='直接支持本行动的外部原文。')


class ChairAdoptedAction(CoordinatedAction):
    adopt_judgment_key: JudgmentKey


class UnresolvedIssue(StrictModel):
    missing_information: ChairNarrative = Field(description='写明影响决策的具体缺失资料。')
    why_it_matters: ChairNarrative = Field(description='说明资料缺失影响的临床判断。')
    how_to_obtain: ChairNarrative = Field(description='明确调取资料或补充检查的方式。')
    responsible_specialty: ChairNarrative = Field(description='写明能取得资料的专科或团队。')
    decision_branch: ChairNarrative = Field(description='说明取得资料后如何改变拟议处置。')
    action_keys: list[SemanticKey] = Field(default_factory=list)


class ChairSynthesis(StrictModel):
    overall_assessment: OverallAssessment
    specialist_dispositions: list[ChairDisposition]
    actions: list[ChairAction | ChairAdoptedAction] = Field(description='在现有资料下可讨论的临床与信息获取行动，含条件性路径。')
    unresolved_issues: list[UnresolvedIssue]
    no_action_reason: ChairNarrative | None = Field(default=None, description='仅在没有可提出的评估、资料获取、条件性诊疗或暂缓建议时说明病例理由。')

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
