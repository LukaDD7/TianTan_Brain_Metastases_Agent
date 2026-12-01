from __future__ import annotations

import re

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
PHARMACY_NAMES = {'unreviewed': '待核实', 'conditional': '带条件', 'reviewed': '已核对', 'not_applicable': '无相关组件或操作'}
PRIORITY_NAMES = {'preferred': '首选讨论', 'alternative': '备选讨论', 'supporting': '配套行动'}
INTENT_NAMES = {'consider': '拟议', 'conditional': '有条件', 'defer': '暂缓', 'avoid': '避免'}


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


def _patient_line(item):
    context = [part for part in (item.observation_date, item.anatomical_compartment,
                                 f'对照 {item.comparison_target}' if item.comparison_target else None) if part]
    suffix = '（' + '，'.join(context) + '）' if context else ''
    return _entry(item.statement + suffix, item.p_refs)


def _assessment_line(item):
    return _entry(item.statement, item.p_refs, item.e_refs)


def _gap_line(gap):
    return _entry(f'{gap.missing_information}。影响 {gap.why_it_matters}。由 {gap.responsible_specialty} 获取，'
                  f'{gap.how_to_obtain}。决策分支 {gap.decision_branch}')


def _component(component):
    return ' / '.join(part for part in (component.name, component.route, component.formulation) if part)


def _medication_line(item):
    status = {'current': '当前', 'recent': '近期', 'held': '暂停', 'stopped': '停用', 'historical': '既往', 'unknown': '待核实'}
    return _entry(f'{_component(item.component)}（{status[item.status]}） {item.actual_use}', item.p_refs)


def _parameter_line(parameter):
    display = ' '.join(item for item in (parameter.name, parameter.value, parameter.unit) if item)
    return _entry(display + '。前提 ' + '、'.join(parameter.conditions), e_refs=parameter.e_refs)


def _action_lines(action):
    title = f'{PRIORITY_NAMES[action.priority]} · {INTENT_NAMES[action.intent]} · {action.action}'
    lines = [_entry(title, action.p_refs, action.e_refs), f'  - {text(action.rationale)}']
    if action.components:
        lines.append('  - 成分 ' + '、'.join(text(_component(component)) for component in action.components))
    if action.procedure:
        lines.append('  - 操作 ' + text(action.procedure))
    if action.pharmacy_review_status != 'not_applicable':
        lines.append(f'  - 药学核对 {PHARMACY_NAMES[action.pharmacy_review_status]}')
    for label, values in [('执行前提', action.prerequisites), ('风险', action.risks), ('备选', action.alternatives)]:
        if values:
            lines.append(f'  - {label} ' + '、'.join(text(value) for value in values))
    lines.extend('  ' + _parameter_line(parameter) for parameter in action.parameters)
    return lines


def _specialty_lines(details):
    if isinstance(details, ImagingDetails):
        for item in details.lesions:
            date_context = '、'.join(part for part in (item.observation_date, item.anatomical_compartment, item.comparison_target) if part)
            parts = [item.location, item.size_as_reported, item.imaging_appearance, date_context]
            yield _entry(' · '.join(part for part in parts if part), item.p_refs)
    elif isinstance(details, OncologyDetails):
        if details.cancer_type:
            yield _patient_line(details.cancer_type)
        for episode in details.episodes:
            components = '、'.join(_component(component) for component in episode.components)
            parts = [episode.treatment_line, components, '、'.join(episode.administration_dates_as_reported), episode.stop_reason]
            if any(parts):
                yield _entry(' · '.join(part for part in parts if part), episode.p_refs)
            yield from map(_patient_line, episode.responses)
        yield from map(_medication_line, details.actual_medications)
    elif isinstance(details, MolecularDetails):
        for row in details.results:
            display = ' · '.join(part for part in (row.alteration, row.specimen, row.assay, row.result_status) if part)
            yield _patient_line(row.model_copy(update={'statement': f'{row.statement}（{display}）'}))
    elif isinstance(details, NeurosurgeryDetails):
        if details.urgency:
            yield _assessment_line(details.urgency)
        yield from map(_assessment_line, details.procedure_goals + details.operative_conditions_and_risks)
    elif isinstance(details, RadiationDetails):
        yield from map(_patient_line, details.prior_irradiation)
        for plan in details.plans:
            yield _entry(f'{plan.technique} · 靶区 {plan.target}', plan.p_refs, plan.e_refs)
            for parameter in (plan.total_dose, plan.dose_per_fraction, plan.fractions):
                if parameter:
                    yield '  ' + _parameter_line(parameter)
    elif isinstance(details, PharmacyDetails):
        yield from map(_medication_line, details.reconciled_medications)
        for check in details.checks:
            yield _entry(f'{check.target} · {PHARMACY_NAMES[check.status]} · {check.assessment}', check.p_refs, check.e_refs)
        yield from map(_assessment_line, details.interactions + details.perioperative_conditions + details.monitoring)


def _evidence_line(use):
    parts = [use.claim, f'人群适用性 {use.population_match}', use.disease_compartment,
             use.treatment_line, use.endpoint, '、'.join(use.limitations)]
    return _entry(' · '.join(part for part in parts if part), e_refs=use.e_refs)


def render_markdown(report, *, research=False):
    title = '# 脑转移多专科 MDT 授权研究稿' if research else '# 脑转移多专科 MDT 报告'
    lines = [title, '', report.research_notice, '',
             f'报告完整性 **{REPORT_STATES[report.status]}**']
    if research:
        lines.extend(['', '**供授权人员核对。包含待核实候选和可能有审核问题的内容。**'])
    if report.clinical_as_of:
        lines.append(f'临床时点 {text(report.clinical_as_of)}')
    if report.last_observation_date:
        lines.append(f'最近已确认的观察日期 {text(report.last_observation_date)}')
    if report.knowledge_cutoff:
        lines.append(f'知识截止 {text(report.knowledge_cutoff)}')
    lines.extend(['', '## 患者当前状态及关键时间线', ''])
    if report.decision:
        lines.extend(map(_assessment_line, report.decision.current_status))
        lines.extend(map(_patient_line, report.decision.timeline))
    else:
        lines.extend(['当前状态由原始病历及下方专科观察供临床团队核对。', ''])
        lines.extend(map(_patient_line, report.timeline))

    for run in report.specialists:
        record, opinion = run.record, run.opinion
        lines.extend(['', f'## {ROLE_NAMES[record.role]}独立评估', '', f'评估状态 {STATUS_NAMES[record.execution_status]}'])
        if not opinion:
            lines.extend(['', '该专业意见缺席，涉及该科的判断仍需临床核查。'])
            continue
        _section(lines, '### 病历观察', map(_patient_line, opinion.patient_findings))
        details = _specialty_lines(opinion.specialty_details)
        _section(lines, '### 专科结果', [*map(_assessment_line, opinion.assessment), *details])
        _section(lines, '### 证据适用性', map(_evidence_line, opinion.evidence_uses))
        _section(lines, '### 讨论方案', (line for action in opinion.proposed_actions for line in _action_lines(action)))
        _section(lines, '### 决策缺口', map(_gap_line, opinion.decision_gaps))
        _section(lines, '### 专科限制', (_entry(item) for item in opinion.limitations))

    lines.extend(['', '## MDT 综合决策', ''])
    if report.decision:
        decision = report.decision
        lines.extend(line for action in decision.actions for line in _action_lines(action))
        _section(lines, '### 局部与系统治疗时序', map(_assessment_line, decision.sequence))
        _section(lines, '### 专科意见差异', (
            _entry('、'.join(ROLE_NAMES[role] for role in item.roles) + ' · ' + item.statement, item.p_refs, item.e_refs)
            for item in decision.specialist_differences))
        _section(lines, '### 信息获取与决策分支', map(_gap_line, decision.decision_gaps))
    else:
        lines.append('综合行动待临床团队核查。')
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
    lines.extend(['', '## 未解决问题和安全限制', ''])
    lines.extend(_entry(item) for item in report.limitations)
    if report.decision:
        lines.extend(_entry(item) for item in report.decision.uncertainties)
    return '\n'.join(lines) + '\n'
