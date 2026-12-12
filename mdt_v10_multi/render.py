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
REPORT_STATES = {'complete': '已生成综合稿及各科评估', 'restricted': '历史受限状态', 'incomplete': '评估不完整'}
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
    if getattr(item, 'directed', False) and len(ids) > 1:
        return f'（后续行动 {ids[0]} · 前置行动 {"、".join(ids[1:])}）'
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


def _needs_clinical_resolution(findings):
    return any(item.severity == 'critical' or (
        item.severity == 'major' and item.category in {
            'patient_fact', 'evidence', 'applicability', 'contradiction', 'clinical_safety', 'pharmacy',
        }) for _, item in findings)


def _action_lines(action, *, research=False, findings=(), section_findings=(), disposition=None):
    unsafe = action.pharmacy_review_status == 'unsafe'
    flagged = _needs_clinical_resolution([*findings, *section_findings])
    if disposition and disposition.disposition in {'decline', 'correct'}:
        status = '原专科提案 · ' + DISPOSITION_NAMES[disposition.disposition]
    elif unsafe:
        status = '暂不采纳'
    elif flagged:
        status = '原候选方案 · 独审问题待处理'
    elif action.intent in {'defer', 'avoid'}:
        status = INTENT_NAMES[action.intent]
    else:
        status = f'{PRIORITY_NAMES[action.priority]} · {INTENT_NAMES[action.intent]}'
    title = ' · '.join(part for part in (getattr(action, 'action_id', None), status, action.action) if part)
    lines = [_entry(title, action.p_refs, action.e_refs), f'  - {text(action.rationale)}']
    if disposition and disposition.disposition in {'decline', 'correct'}:
        lines.append('  ' + _entry(disposition.statement, disposition.p_refs, disposition.e_refs))
    if unsafe or flagged:
        lines.append('  - 供临床复核。须处理所列问题后再评估实施及相关参数。')
    if section_findings:
        numbers = '、'.join(str(number) for number, _ in section_findings)
        lines.append(f'  - 所属栏目独审待核事项 {numbers}。')
    lines.extend('  ' + line for line in _findings(findings))
    if note := _source_note(action):
        lines.append('  - ' + note)
    if action.components:
        lines.append('  - 成分 ' + '、'.join(text(_component(component)) for component in action.components))
    if action.procedure:
        lines.append('  - 操作 ' + text(action.procedure))
    if undefined_regimen(action):
        lines.append('  - 治疗方向待明确具体成分，药学及给药条件待核实。')
    if missing_procedure_target(action):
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


def _review_followups(followups):
    severity = {'critical': '危急', 'major': '重大', 'minor': '轻微'}
    for item in followups:
        finding = item.finding
        yield _entry(
            f"来源运行 {item.source_run_id}、未选重审稿 {item.source_draft_sha256} 的 {severity[finding.severity]} "
            f"{finding.category} 问题，目标为当前仍保留的行动 {item.target_action_id}。"
            f"{finding.description} 需核查 {finding.required_change}",
            finding.p_refs, finding.e_refs)
        if item.status == 'awaiting_selected_draft_review':
            status = '该行动及所引来源范围未被本轮修订。此项临床异议尚未由针对当前选稿的配对独审确认。'
        else:
            status = ('当前选稿的配对重审已收到此提示，但没有将同一问题作为当前稿 Finding 报告。'
                      '这保留了原异议与其来源，供医生判断。')
        yield _entry(
            f'来源重审回执 {item.source_review_sha256}，来源稿 {item.source_draft_sha256}。'
            f'当前选稿 {item.selected_draft_sha256}。{status}')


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
    if report.decision and report.review_status == 'unavailable':
        lines.append('**以下综合为待独立审核的讨论稿，临床团队应复核每项行动及实施条件。**')
    if report.synthesis_mode:
        mode = {'final': '综合评估', 'provisional': '部分交接下的综合评估', 'not_run': '主席未执行'}
        lines.append(f'综合模式 **{mode[report.synthesis_mode]}**')
    if report.chair_readiness and not report.chair_readiness.final_ready:
        if research:
            lines.append('交接记录 · ' + '；'.join(
                f'{item.role}/{item.code}' for item in report.chair_readiness.blockers))
        else:
            _section(lines, '### 综合时需补核的交接事项', (
                _entry(f'{ROLE_NAMES.get(item.role, item.role)} · {item.detail}')
                for item in report.chair_readiness.blockers))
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
    lines.extend(['', '<a id="case-timeline"></a>'])
    lines.extend(['', '## 患者当前状态及关键时间线', ''])
    findings = list(enumerate(report.audit_findings or (), 1))
    displayed_findings = set()

    def at(*paths):
        return [(number, finding) for number, finding in findings
                if any(finding.target == path or finding.target.startswith(path + '/') for path in paths)]

    def ancestors(path):
        return [(number, finding) for number, finding in findings if path.startswith(finding.target + '/')]

    def annotate_status(line, attached):
        if _needs_clinical_resolution(attached):
            line = '- 原稿条目 · 独审问题待处理 · ' + line.removeprefix('- ')
        return line

    def annotated(line, path):
        attached = at(path)
        displayed_findings.update(number for number, _ in attached)
        yield annotate_status(line, [*attached, *ancestors(path)])
        yield from ('  ' + entry for entry in _findings(attached))

    timeline = list(_timeline_items(report, report.decision.timeline if report.decision else report.timeline))
    if report.decision:
        for index, item in enumerate(report.decision.current_status):
            lines.extend(annotated(assessment_line(item), f'current_status/{index}'))
        indices = {id(row): index for index, row in enumerate(report.decision.timeline)}
        for item in timeline:
            lines.extend(annotated(patient_line(item), f'timeline/{indices[id(item)]}'))
    else:
        lines.extend(['当前状态由原始病历及下方专科观察供临床团队核对。', ''])
        lines.extend(map(patient_line, timeline))
    timeline_sources = {observation_signature(row): set(row.p_refs) for row in timeline
                        if not disputed_observation(row, disputed_observations)}

    lines.extend(['', '## MDT 综合决策', ''])
    if report.decision:
        decision = report.decision
        source_findings = [(number, finding) for number, finding in findings
                           if finding.scope == 'decision' and finding.target.startswith('specialists/')]
        if _needs_clinical_resolution(at('decision', 'report')):
            lines.append('**独审提出全稿层面的问题。以下候选须结合该审核意见复核。**')
        if _needs_clinical_resolution(source_findings):
            lines.append('**独审问题待处理 · 综合稿仍涉及独审有异议的原始专科判断。请结合下列意见复核相关决策。**')
            lines.extend(_findings(source_findings))
        action_section_findings = [(number, finding) for number, finding in at('actions')
                                   if finding.target == 'actions' and _needs_clinical_resolution([(number, finding)])]
        action_findings = {
            action.action_id: at(f'actions/{index}', f'actions/{action.action_id}')
            for index, action in enumerate(decision.actions)
        }
        affected_actions = {action.action_id for action in decision.actions
                            if action.pharmacy_review_status == 'unsafe' or action_section_findings
                            or _needs_clinical_resolution(action_findings[action.action_id])}
        pending = affected_actions | {action.action_id for action in decision.actions
                                     if action.intent in {'avoid', 'defer'}}
        dependencies = {}
        for step in decision.sequence:
            if step.directed and len(step.action_ids) > 1:
                dependent, *prerequisites = step.action_ids
                dependencies.setdefault(dependent, set()).update(prerequisites)
        while True:
            additional = {dependent for dependent, prerequisites in dependencies.items()
                          if prerequisites & pending} - pending
            if not additional:
                break
            pending.update(additional)
        for action in decision.actions:
            attached = action_findings[action.action_id]
            displayed_findings.update(number for number, _ in attached)
            lines.extend(_action_lines(action, research=research, findings=attached, section_findings=action_section_findings))
            if prerequisites := sorted(dependencies.get(action.action_id, set()) & pending):
                lines.append(f'  - 前置行动待核或暂缓（{"、".join(prerequisites)}）。实施前核对前置结果或替代路径。')
        if decision.no_action_reason:
            lines.extend(annotated(_entry(decision.no_action_reason), 'no_action_reason'))
        sequence_lines = []
        for index, step in enumerate(decision.sequence):
            step_findings = at(f'sequence/{index}')
            displayed_findings.update(number for number, _ in step_findings)
            linked = [action_id for action_id in step.action_ids if action_id in affected_actions]
            note = ('独审问题待处理 · ' if _needs_clinical_resolution([*step_findings, *ancestors(f'sequence/{index}')])
                    else '')
            if linked:
                note += f'关联行动待复核（{"、".join(linked)}） · '
            if step.directed and (prerequisites := [item for item in step.action_ids[1:] if item in pending]):
                note += f'前置行动待核或暂缓（{"、".join(prerequisites)}） · '
            sequence_lines.append(_entry(note + step.statement + _action_refs(step) + _source_note(step),
                                         step.p_refs, step.e_refs))
            sequence_lines.extend('  ' + line for line in _findings(step_findings))
        _section(lines, '### 行动时序', sequence_lines)
        _section(lines, '### 专科意见差异', (
            line for index, item in enumerate(decision.specialist_differences)
            for line in annotated(_entry('、'.join(ROLE_NAMES[role] for role in item.roles) + ' · '
                                        + item.statement + _source_note(item), item.p_refs, item.e_refs),
                                  f'specialist_differences/{index}')))
        _section(lines, '### 信息获取与决策分支', (
            line for index, gap in enumerate(decision.decision_gaps)
            for line in annotated(_gap_line(gap), f'decision_gaps/{index}')))
        _section(lines, '### 综合稿待核事项', _findings(
            (number, finding) for number, finding in findings
            if number not in displayed_findings and not finding.target.startswith('specialists/')))
    else:
        lines.append('综合行动待临床团队核查。')
    _section(lines, '### 药学变更复核', _delta_check_lines(report))
    if not research:
        _section(lines, '### 审核核对备注', map(_entry, report.audit_verification_notes))

    uncertainties = report.decision.uncertainties if report.decision else []
    _section(lines, '## 未解决问题和安全限制', map(_entry, [*report.limitations, *uncertainties]))
    if report.initial_input_limitations:
        _section(lines, '## 病例准备阶段的资料局限', [
            '以下记录来自取证前的病例准备。本轮取证结果见「重要证据及来源」。',
            *map(_entry, report.initial_input_limitations),
        ])

    for run in report.specialists:
        record, opinion = run.record, run.opinion
        lines.extend(['', f'## {ROLE_NAMES[record.role]}独立评估', '', f'评估状态 {STATUS_NAMES[record.execution_status]}'])
        if not opinion:
            lines.extend(['', '该专业意见缺席，涉及该科的判断仍需临床核查。'])
            _section(lines, '### 独审待核事项', _findings(at(f'specialists/{record.role}')))
            continue
        if any(item.stage == record.role for item in report.isolated_items):
            lines.extend(['', '本科部分交接。待核条目见已隔离的提交。'])
        scope = f'specialists/{record.role}'
        _section(lines, '### 独审待核事项', _findings(at(scope)))
        dispositions = [(index, item) for index, item in enumerate(report.specialist_dispositions)
                        if item.target.split('/')[1] == record.role]
        disposition_lines = []
        for index, item in dispositions:
            line, *original = _source_disposition(item, opinion)
            path = f'specialist_dispositions/{index}'
            attached = [*at(path), *ancestors(path)]
            if item.disposition not in {'decline', 'correct'}:
                attached.extend([*at(item.target), *ancestors(item.target)])
            disposition_lines.extend([annotate_status(line, attached), *original])
            disposition_lines.extend('  ' + entry for entry in _findings(at(path)))
        _section(lines, '### 主席对原始意见的处置', disposition_lines)
        observations = [row for row in opinion.patient_findings
                        if not row.p_refs or disputed_observation(row, disputed_observations)
                        or not set(row.p_refs) <= timeline_sources.get(observation_signature(row), set())]
        shared = (['- 本科与病程重复的观察见[关键时间线](#case-timeline)。']
                  if len(observations) < len(opinion.patient_findings) else [])
        _section(lines, '### 病历观察', [*shared, *map(patient_line, observations)])
        details = _specialty_lines(opinion.specialty_details, patient_line, assessment_line)
        assessments = [annotate_status(assessment_line(item), [*at(path), *ancestors(path)])
                       for index, item in enumerate(opinion.assessment)
                       for path in (f'{scope}/assessment/{index}',)]
        _section(lines, '### 专科结果', [*assessments, *details])
        _section(lines, '### 证据适用性', map(_evidence_line, opinion.evidence_uses))
        by_target = {item.target: item for _, item in dispositions}
        action_lines = []
        for index, action in enumerate(opinion.proposed_actions):
            target = f'{scope}/proposed_actions/{index}'
            action_lines.extend(_action_lines(action, findings=at(target), section_findings=ancestors(target),
                                              disposition=by_target.get(target)))
        _section(lines, '### 讨论方案', action_lines)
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
    _section(lines, '## 未选稿审核提示', _review_followups(report.review_followups))
    lines.extend(['', '## 重要证据及来源', ''])
    for item in report.evidence:
        lines.append(f'- <a id="{item.id.lower()}"></a> **{item.id}** · {text(item.title)} · {text(item.locator)}')
        if match := re.fullmatch(r'PMID:([0-9]+)#abstract', item.locator):
            lines.append(f'  - [PubMed 摘要](https://pubmed.ncbi.nlm.nih.gov/{match[1]}/)')
        if item.publication_date:
            lines.append(f'  - 发表或版本日期 {text(item.publication_date)}')
        lines.append(f'  - {text(item.excerpt)}')
    if not report.evidence:
        lines.append('本次未登记可用的外部证据。')
    _section(lines, '### 病历来源', (
        f'- <a id="{span.id.lower()}"></a> **{span.id}** · {text(span.text)}' for span in report.patient_sources))
    return '\n'.join(lines) + '\n'
