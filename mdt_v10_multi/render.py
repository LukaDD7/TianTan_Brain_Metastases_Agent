from __future__ import annotations

import re

from .chair_assembly import disputed_observation, observation_signature
from .decision import DRAFT_SECTIONS
from .pharmacy import missing_procedure_target, undefined_regimen
from .models import (
    ImagingDetails, MolecularDetails, NeurosurgeryDetails, OncologyDetails, PharmacyDetails,
    RadiationDetails,
)


ROLE_NAMES = {
    'imaging': '影像科', 'primary_oncology': '原发肿瘤内科', 'molecular_pathology': '分子病理科',
    'neurosurgery': '神经外科', 'radiation': '放射肿瘤科', 'oncology_pharmacy': '肿瘤药学',
}
STATUS_NAMES = {'completed': '已完成', 'not_applicable': '经评估不适用', 'failed': '评估失败', 'not_attempted': '未执行'}
REPORT_STATES = {'complete': '已完成独立自动审核', 'restricted': '受限', 'incomplete': '评估不完整'}
REVIEW_STATES = {'reviewed': '已审核', 'major_findings': '有待解决的重要问题',
                 'unavailable': '未取得有效审阅，问题数量未知', 'not_generated': '无可供审阅的主席稿'}
CERTAINTY = {'observed': '已观察', 'reported': '据报', 'uncertain': '不确定', 'conflicting': '记录有分歧'}
PHARMACY_NAMES = {'unreviewed': '来源或适用性待核实', 'conditional': '已核对，实施仍需满足条件',
                  'reviewed': '已核对', 'unsafe': '发现安全或适用性问题', 'not_applicable': '无需药学核对'}
PRIORITY_NAMES = {'preferred': '首选讨论', 'alternative': '备选讨论', 'supporting': '配套行动'}
INTENT_NAMES = {'consider': '拟议', 'conditional': '有条件', 'defer': '暂缓', 'avoid': '避免'}
DISPOSITION_NAMES = {'adopt': '采纳', 'conditional': '有条件采纳', 'correct': '主席提出纠正', 'decline': '未采纳',
                     'no_effect': '不影响当前决策'}
DRAFT_SECTION_NAMES = dict(zip(DRAFT_SECTIONS, ('当前状态', '时间线', '行动', '时序', '专科差异', '专科处置', '信息缺口', '未确定事项')))


def text(value):
    # Treat model/source strings as plain text, independently of the Markdown viewer.
    return re.sub(r'([\\`*_\[\]<>#!|~])', r'\\\1', str(value or '').replace('\n', ' '))


def sources(p_refs=(), e_refs=()):
    return ' '.join(f'[{identifier}](#{identifier.lower()})' for identifier in dict.fromkeys((*p_refs, *e_refs)))


def _entry(value, p_refs=(), e_refs=()):
    refs = sources(p_refs, e_refs)
    return f'- {text(value)}{(" " + refs) if refs else ""}'


def _section(lines, heading, entries):
    entries = list(entries)
    if entries:
        lines.extend(['', heading, '', *entries])


def _patient_line(item, *, statement=None, disputed=False):
    context = [part for part in (CERTAINTY[item.certainty], item.observation_date, item.anatomical_compartment,
                                 f'对照 {item.comparison_target}' if item.comparison_target else None) if part]
    suffix = '（' + '，'.join(context) + '）' if context else ''
    prefix = '独审提示事实待核 · ' if disputed else ''
    return _entry(prefix + (item.statement if statement is None else statement) + suffix, item.p_refs)


def _timeline_items(report, timeline):
    patient = {span.id: span.text for span in report.patient_sources}
    # A grouped molecular report is a source document, also rendered in its specialty section.
    report_groups = [item for run in report.specialists
                     if run.record.role == 'molecular_pathology' and run.opinion
                     for item in run.opinion.patient_findings
                     if item.observation_date is None and all(ref in patient for ref in item.p_refs)
                     and item.statement == '\n'.join(patient[ref] for ref in item.p_refs)]
    for item in sorted(timeline, key=lambda row: (row.observation_date is None, row.observation_date or '')):
        if item not in report_groups:
            yield item


def _assessment_line(item, *, disputed=False):
    prefix = '独审提示事实待核 · ' if disputed else ''
    return _entry(prefix + item.statement + _source_note(item), item.p_refs, item.e_refs)


def _source_note(item):
    return '（来源关系待核）' if getattr(item, 'source_status', None) == 'unresolved' else ''


def _gap_line(gap):
    missing, impact, owner, obtain, branch = (
        value.strip().rstrip('。.') for value in (gap.missing_information, gap.why_it_matters,
                                                  gap.responsible_specialty, gap.how_to_obtain, gap.decision_branch)
    )
    return _entry(f'{missing}。影响 {impact}。由 {owner} 获取，{obtain}。决策分支 {branch}' + _action_refs(gap))


def _action_refs(item):
    ids = getattr(item, 'action_ids', ())
    return '（涉及 ' + '、'.join(ids) + '）' if ids else ''


def _component(component):
    return ' / '.join(part for part in (component.name, component.route, component.formulation) if part)


def _medication_line(item):
    status = {'current': '当前', 'recent': '近期', 'held': '暂停', 'stopped': '停用', 'historical': '既往', 'unknown': '待核实'}
    context = ' · '.join(part for part in (item.event_date, item.actual_use, item.historical_relevance) if part)
    return _entry(f'{_component(item.component)}（{status[item.status]}） {context}', item.p_refs)


def _parameter_line(parameter):
    display = ' '.join(item for item in (parameter.name, parameter.value, parameter.unit) if item)
    if parameter.conditions:
        display += '。前提 ' + '、'.join(parameter.conditions)
    return _entry(display, e_refs=parameter.e_refs)


def _action_lines(action, *, research=False):
    title = ' · '.join(part for part in (getattr(action, 'action_id', None), PRIORITY_NAMES[action.priority],
                                         INTENT_NAMES[action.intent], action.action) if part)
    lines = [_entry(title, action.p_refs, action.e_refs), f'  - {text(action.rationale)}']
    if research and (note := _source_note(action)):
        lines.append('  - ' + note)
    if action.components:
        lines.append('  - 成分 ' + '、'.join(text(_component(component)) for component in action.components))
    if action.procedure:
        lines.append('  - 操作 ' + text(action.procedure))
    if research and undefined_regimen(action):
        lines.append('  - 治疗方向待明确具体成分，药学及给药条件待核实。')
    if research and missing_procedure_target(action):
        lines.append('  - 操作名称或对应的药学安全范围待核实。')
    if getattr(action, 'action_id', None):
        lines.append(f'  - 药学核对 {PHARMACY_NAMES[action.pharmacy_review_status]}')
        match = action.pharmacy_match
        if research and match:
            lines.append('  - 对应药学记录 ' + '、'.join(text(target) for target in match.check_targets))
        if research and action.pharmacy_change:
            lines.append('  - 药学变化 ' + text(action.pharmacy_change))
    for label, values in [('执行前提', action.prerequisites), ('药学条件', action.pharmacy_conditions),
                          ('风险', action.risks), ('备选', action.alternatives)]:
        if values:
            lines.append(f'  - {label} ' + '、'.join(text(value) for value in values))
    lines.extend('  ' + _parameter_line(parameter) for parameter in action.parameters)
    return lines


def _check_line(check):
    return _entry(f'{check.target} · {PHARMACY_NAMES[check.status]} · {check.assessment}', check.p_refs, check.e_refs)


def _delta_check_lines(report):
    for check in report.pharmacy_delta_checks:
        yield _check_line(check)
        for action in report.decision.actions if report.decision else ():
            if (check.target.startswith(f'chair_delta/actions/{action.action_id}/')
                    or action.pharmacy_match and check.target in action.pharmacy_match.check_targets):
                yield f'  - 本稿行动 {text(action.action_id)}（{PHARMACY_NAMES[action.pharmacy_review_status]}）'


def _disposition_line(item):
    role = ROLE_NAMES[item.target.split('/')[1]]
    return _entry(f'{role} · {DISPOSITION_NAMES[item.disposition]} · {item.statement}{_source_note(item)}（原始交接 {item.target}）',
                  item.p_refs, item.e_refs)


def _revision_lines(edits, initial):
    for field in DRAFT_SECTIONS:
        for edit in getattr(edits, field):
            name = DRAFT_SECTION_NAMES[field]
            prior = getattr(initial, field)[edit.index] if edit.index is not None else None
            operation = '补充' if prior is None else '撤回' if edit.replacement is None else '修订'
            action_id = getattr(edit.replacement or prior, 'action_id', None)
            location = f'（原稿第 {edit.index + 1} 项）' if prior is not None else ''
            if action_id:
                location = f'（{action_id}）'
            addressed = (' · 上一轮待处理问题 ' + '、'.join(str(i + 1) for i in edit.finding_indices)
                         if edit.finding_indices else '')
            yield _entry(f'{operation}{name}{location}。{edit.reason}{addressed}')
    if edits.no_action_reason:
        yield _entry('无法形成行动的临床理由 · ' + edits.no_action_reason)


def _source_disposition(item, opinion):
    yield _disposition_line(item)
    if item.disposition not in {'correct', 'decline'}:
        return
    value = opinion.model_dump()
    for part in item.target.split('/')[2:]:
        value = value[int(part)] if isinstance(value, list) else value[part]
    if isinstance(value, dict):
        for key in ('statement', 'action', 'claim', 'assessment', 'actual_use', 'technique', 'missing_information'):
            if isinstance(value.get(key), str):
                yield '  ' + _entry('所指原始条目 · ' + value[key], value.get('p_refs', []), value.get('e_refs', []))
                break
    elif isinstance(value, str):
        yield '  ' + _entry('所指原始条目 · ' + value)


def _findings(findings):
    severity = {'critical': '危急', 'major': '重大', 'minor': '轻微'}
    for i, finding in findings:
        scope = '原始专科意见' if finding.scope == 'source_opinion' else '有效决策'
        yield _entry(f'{i} · {severity[finding.severity]} · {scope} · {finding.target} · '
                     f'{finding.description}。{finding.required_change}', finding.p_refs, finding.e_refs)


def _specialty_lines(details, patient_line, assessment_line):
    if isinstance(details, ImagingDetails):
        for item in details.lesions:
            parts = (item.location, item.size_as_reported, item.imaging_appearance, item.statement)
            statement = ' · '.join(dict.fromkeys(part for part in parts if part))
            yield patient_line(item, statement=statement)
    elif isinstance(details, OncologyDetails):
        if details.cancer_type:
            yield patient_line(details.cancer_type)
        for episode in details.episodes:
            components = '、'.join(_component(component) for component in episode.components)
            parts = [episode.treatment_line, components, '、'.join(episode.administration_dates_as_reported), episode.stop_reason]
            if any(parts):
                yield _entry(' · '.join(part for part in parts if part), episode.p_refs)
            yield from map(patient_line, episode.responses)
        yield from map(_medication_line, details.actual_medications)
    elif isinstance(details, MolecularDetails):
        for row in details.results:
            display = ' · '.join(part for part in (row.alteration, row.specimen, row.assay, row.result_status) if part)
            yield patient_line(row, statement=f'{row.statement}（{display}）')
    elif isinstance(details, NeurosurgeryDetails):
        if details.urgency:
            yield assessment_line(details.urgency)
        yield from map(assessment_line, details.procedure_goals + details.operative_conditions_and_risks)
    elif isinstance(details, RadiationDetails):
        yield from map(patient_line, details.prior_irradiation)
        for plan in details.plans:
            yield _entry(f'{plan.technique} · 靶区 {plan.target}', plan.p_refs, plan.e_refs)
            for parameter in (plan.total_dose, plan.dose_per_fraction, plan.fractions):
                if parameter:
                    yield '  ' + _parameter_line(parameter)
    elif isinstance(details, PharmacyDetails):
        yield from map(_medication_line, details.reconciled_medications)
        yield from map(_check_line, details.checks)
        yield from map(assessment_line, details.interactions + details.perioperative_conditions + details.monitoring)


def _evidence_line(use):
    parts = [use.claim, f'人群适用性 {use.population_match}', use.disease_compartment,
             use.treatment_line, use.endpoint, '、'.join(use.limitations)]
    return _entry(' · '.join(part for part in parts if part), e_refs=use.e_refs)


def render_markdown(report, *, research=False, initial=None, revision_edits=None, disputed_observations=()):
    def patient_line(item, *, statement=None):
        return _patient_line(item, statement=statement,
                             disputed=disputed_observation(item, disputed_observations))

    def assessment_line(item):
        return _assessment_line(item, disputed=disputed_observation(item, disputed_observations))

    title = '# 脑转移多专科 MDT 授权研究稿' if research else '# 脑转移多专科 MDT 报告'
    lines = [title, '', report.research_notice, '',
             f'报告完整性 **{REPORT_STATES[report.status]}**']
    review_label = {'evidence_auditor': '初审', 're_review': '重审'}.get(report.selected_review_stage, '独审')
    lines.append(f'本稿{review_label} · {REVIEW_STATES[report.review_status]}')
    if report.synthesis_mode:
        mode = {'final': 'Final MDT Synthesis', 'provisional': 'Provisional Synthesis', 'not_run': 'Chair 未执行'}
        lines.append(f'综合模式 **{mode[report.synthesis_mode]}**')
    if report.chair_readiness and not report.chair_readiness.final_ready:
        lines.append('Final Readiness 未通过：' + '；'.join(
            f'{item.role}/{item.code}' for item in report.chair_readiness.blockers))
    if research:
        lines.extend(['', '**供授权人员核对。包含待核实候选和可能有审核问题的内容。**'])
        if report.selected_draft_sha256:
            selected = {'evidence_auditor': '初稿', 're_review': '修订稿'}.get(report.selected_review_stage, '待核验稿件')
            lines.append(f'本报告采用 **{selected}**。稿件 SHA-256 `{report.selected_draft_sha256}`。')
        else:
            lines.append('本次主席稿缺席。以下保留已取得的专科原件。')
    if report.clinical_as_of:
        lines.append(f'临床时点 {text(report.clinical_as_of)}')
    if report.last_observation_date:
        lines.append(f'最近病程观察日期 {text(report.last_observation_date)}')
    if report.knowledge_cutoff:
        lines.append(f'知识截止 {text(report.knowledge_cutoff)}')
    if research:
        lines.extend(['', '<a id="case-timeline"></a>'])
    lines.extend(['', '## 患者当前状态及关键时间线', ''])
    timeline = list(_timeline_items(report, report.decision.timeline if report.decision else report.timeline))
    if report.decision:
        lines.extend(map(assessment_line, report.decision.current_status))
    else:
        lines.extend(['当前状态由原始病历及下方专科观察供临床团队核对。', ''])
    lines.extend(map(patient_line, timeline))
    timeline_sources = {observation_signature(row): set(row.p_refs) for row in timeline
                        if research and not disputed_observation(row, disputed_observations)}

    if research:
        findings = list(enumerate(report.audit_findings or (), 1))
        _section(lines, '## 当前稿重点待核', _findings(
            (number, item) for number, item in findings if item.scope == 'decision' and item.severity in {'critical', 'major'}))
    lines.extend(['', '## MDT 综合决策', ''])
    if report.decision:
        decision = report.decision
        lines.extend(line for action in decision.actions for line in _action_lines(action, research=research))
        if decision.no_action_reason:
            lines.append(text(decision.no_action_reason))
        _section(lines, '### 行动时序', (_entry(step.statement + _action_refs(step) + _source_note(step), step.p_refs, step.e_refs)
                                          for step in decision.sequence))
        _section(lines, '### 专科意见差异', (
            _entry('、'.join(ROLE_NAMES[role] for role in item.roles) + ' · ' + item.statement + _source_note(item),
                   item.p_refs, item.e_refs)
            for item in decision.specialist_differences))
        _section(lines, '### 信息获取与决策分支', map(_gap_line, decision.decision_gaps))
    else:
        lines.append('综合行动待临床团队核查。')
    if not research:
        _section(lines, '### 专科意见处置', map(_disposition_line, report.specialist_dispositions))
    else:
        _section(lines, '### 药学变更复核', _delta_check_lines(report))

    uncertainties = report.decision.uncertainties if report.decision else []
    _section(lines, '## 未解决问题和安全限制', map(_entry, [*report.limitations, *uncertainties]))

    for run in report.specialists:
        record, opinion = run.record, run.opinion
        lines.extend(['', f'## {ROLE_NAMES[record.role]}独立评估', '', f'评估状态 {STATUS_NAMES[record.execution_status]}'])
        if not opinion:
            lines.extend(['', '该专业意见缺席，涉及该科的判断仍需临床核查。'])
            continue
        if research:
            if any(item.stage == record.role for item in report.isolated_items):
                lines.extend(['', '本科部分交接。待核条目见已隔离的提交。'])
            scope = f'specialists/{record.role}'
            _section(lines, '### 有待核对的专科条目', _findings((number, item) for number, item in findings
                     if item.target == scope or item.target.startswith(scope + '/')))
            dispositions = [item for item in report.specialist_dispositions if item.target.split('/')[1] == record.role]
            _section(lines, '### 主席对原始意见的处置',
                     (line for item in dispositions for line in _source_disposition(item, opinion)))
        observations = [row for row in opinion.patient_findings
                        if not research or not row.p_refs or disputed_observation(row, disputed_observations)
                        or not set(row.p_refs) <= timeline_sources.get(observation_signature(row), set())]
        shared = (['- 本科与病程重复的观察见[关键时间线](#case-timeline)。']
                  if len(observations) < len(opinion.patient_findings) else [])
        _section(lines, '### 病历观察', [*shared, *map(patient_line, observations)])
        details = _specialty_lines(opinion.specialty_details, patient_line, assessment_line)
        _section(lines, '### 专科结果', [*map(assessment_line, opinion.assessment), *details])
        _section(lines, '### 证据适用性', map(_evidence_line, opinion.evidence_uses))
        _section(lines, '### 讨论方案', (line for action in opinion.proposed_actions for line in _action_lines(action, research=research)))
        _section(lines, '### 决策缺口', map(_gap_line, opinion.decision_gaps))
        _section(lines, '### 专科限制', (_entry(item) for item in opinion.limitations))

    if research:
        _section(lines, '## 已隔离且未核实的提交', (
            _entry(f'{ROLE_NAMES.get(item.stage, item.stage)} · {item.location} · {item.reason}')
            for item in report.isolated_items))
        if report.isolated_items:
            lines.extend(['', '原始提交见[科研稿存档](research_review.json)的隔离条目。'])
        if revision_edits and initial:
            _section(lines, '## 主席修订记录', _revision_lines(revision_edits, initial))
            for prior, review in zip(report.review_history, report.review_history[1:]):
                if (review.execution.stage == report.selected_review_stage
                        and review.draft_sha256 == report.selected_draft_sha256):
                    lines.extend(['', f'上一轮待处理问题对应稿件 `{prior.draft_sha256}`。'])
                    break
            lines.extend(['', '逐项修改见[本稿修订记录](revision_edits.json)。'])
        for review in report.review_history:
            label = '初审' if review.execution.stage == 'evidence_auditor' else '重审'
            lines.extend(['', f'## 独立{label}', '', f'{STATUS_NAMES[review.execution.execution_status]} · 稿名指纹 `{review.draft_sha256}`'])
            if review.execution.execution_status == 'completed' and review.findings is not None:
                _section(lines, '### 本轮发现', _findings(enumerate(review.findings, 1)))
            else:
                lines.extend(['', '本轮未取得独立审阅结果，问题数量未知。'])
            _section(lines, '### 稿件与核对记录的对应情况', (_entry(note) for note in review.verification_notes))
            if review.execution.execution_status == 'completed' and review.findings == []:
                lines.extend(['', '本轮未报告新增问题。'])
            if review.resolved_prior_findings:
                indices = '、'.join(str(index + 1) for index in review.resolved_prior_findings)
                lines.extend(['', f'经稿件差异核对及独立重审确认的上一轮待处理问题编号 {indices}。'])
            _section(lines, '### 上一轮遗留的待核问题',
                     _findings(enumerate(review.unresolved_prior_findings, len(review.findings or ()) + 1)))
        if not report.review_history and report.audit_findings is not None:
            _section(lines, '## 独立审核意见', _findings(findings))
    lines.extend(['', '## 重要证据及来源', ''])
    for item in report.evidence:
        lines.append(f'- <a id="{item.id.lower()}"></a> **{item.id}** · {text(item.title)} · {text(item.locator)}')
        if item.publication_date:
            lines.append(f'  - 发表或版本日期 {text(item.publication_date)}')
        lines.append(f'  - {text(item.excerpt)}')
    if not report.evidence:
        lines.append('本次未登记可用的外部证据。')
    _section(lines, '### 病历来源', (
        f'- <a id="{span.id.lower()}"></a> **{span.id}** · {text(span.text)}' for span in report.patient_sources))
    return '\n'.join(lines) + '\n'
