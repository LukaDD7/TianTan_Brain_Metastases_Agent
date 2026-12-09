"""Invented model replies at the HTTP boundary for the workflow acceptance fixture."""
import json
from collections import Counter
from pathlib import Path

import httpx

from mdt_v10_multi.budget import KIMI_TOOL_INSTRUCTION, MultiConfig, StageBoyue
from mdt_v10_multi.models import ClinicalRoles
from mdt_v10_multi.pipeline import PROMPTS, SOURCE_FACTS, run_mdt

FIXTURES = Path(__file__).with_name('fixtures') / 'workflow'
ROLES = {**{r: f'roles/{r}.md' for r in ClinicalRoles}, **{r: f'{r}.md' for r in
         ('prepare', 'pharmacy_delta', 'orchestrator', 'revise', 'evidence_auditor')},
         'orchestrator': 'orchestrator_legacy.md'}
CLOUDSAIL = {'component': {'name': 'Cloudsail', 'route': 'oral', 'formulation': 'tablet'},
             'status': 'current', 'event_date': '2031-04-02', 'actual_use': '自述仍在服用。', 'p_refs': ['P0003']}
PAPERFOLD = {'component': {'name': 'Paperfold', 'route': 'oral', 'formulation': 'capsule'},
             'status': 'recent', 'event_date': '2031-04-03', 'actual_use': '核对页记录实际使用。', 'p_refs': ['P0007']}
LESION = '右额叶强化点的性质待定。'
OPINIONS = {
    'imaging': ('原照射区域图缺失。', 'P0004'),
    'primary_oncology': ('胸部原发灶与颅内灶需分别评价。', 'P0006'),
    'molecular_pathology': ('Q7 结果来自原发部位。', 'P0002'),
    'neurosurgery': ('获取组织前需讨论手功能。', 'P0008'),
    'radiation': ('需核对历史靶区图后再作局部讨论。', 'P0004'),
    'oncology_pharmacy': ('记录中存在互相矛盾的用药状态。', 'P0003'),
}


def reply(stage, context):
    source = {r['id']: r['text'] for r in context['patient_spans']}
    if stage == 'prepare':
        return {'patient_findings': [{'statement': source['P0005'], 'p_refs': ['P0005'],
                                      'observation_date': '2031-04-02', 'date_precision': 'day'}],
                'actual_medications': [CLOUDSAIL], 'evidence_tasks': [
                    {'role': 'shared', 'provider': 'guideline', 'corpus_ids': ['synthetic_orbit'],
                     'query': 'Orbit imaging comparison', 'p_refs': ['P0005']}]}
    if stage in ClinicalRoles:
        statement, p = OPINIONS[stage]
        assessment = {'statement': statement, 'p_refs': [p]}
        if context['evidence']:
            assessment['e_refs'] = [context['evidence'][0]['id']]
        details = {}
        if stage == 'imaging':
            details['lesions'] = [{'statement': LESION, 'location': '右额叶', 'imaging_appearance': '微小强化',
                                    'certainty': 'uncertain', 'p_refs': ['P0005']}]
        if stage == 'molecular_pathology':
            details['results'] = [{'statement': '虚构标记阳性。', 'alteration': 'Q7', 'specimen': '虚构肺腺癌组织标本',
                                    'result_status': 'positive', 'p_refs': ['P0002']}]
        if stage == 'primary_oncology':
            details['actual_medications'] = [CLOUDSAIL]
        if stage == 'oncology_pharmacy':
            details['reconciled_medications'] = [
                dict(CLOUDSAIL, status='held', actual_use='同日日记载暂停。', entry_kind='medication'),
                dict(PAPERFOLD, entry_kind='medication')]
            details['checks'] = [{'target': t['id'], 'status': 'reviewed', 'assessment': '核对提交者自述。',
                                  'p_refs': t['p_refs']} for t in context['pharmacy_targets']]
        return {'applicability': 'applicable', 'assessment': [assessment], 'specialty_details': details}
    if stage == 'orchestrator':
        action = {'action_key': 'map', 'action': '调阅既往靶区图', 'rationale': '确认影像与既往照射区域的关系。',
                  'kind': 'testing', 'intent': 'consider', 'p_refs': ['P0004', 'P0005']}
        return {'current_status': [{'statement': '需综合评估。', 'p_refs': ['P0005']}],
                'timeline': [{'statement': source['P0006'], 'p_refs': ['P0006']}],
                'specialist_dispositions': [{'target': row['opinion']['assessment'][0]['source_id'],
                    'disposition': 'conditional', 'statement': row['opinion']['assessment'][0]['statement'],
                    'p_refs': row['opinion']['assessment'][0]['p_refs']} for row in context['upstream_opinions']
                    if row['opinion'] and row['opinion'].get('assessment')],
                'actions': [action], 'no_action_reason': None,
                'sequence': [{'statement': '先核对靶区资料。', 'action_refs': ['map'], 'p_refs': ['P0004']}]}
    if stage == 'evidence_auditor':
        return {'findings': [{'severity': 'major', 'category': 'omission',
                    'target': context['draft']['current_status'][0]['target_id'], 'description': '未提及右手变化。',
                    'required_change': '补回已有的手功能观察。', 'p_refs': ['P0006'], 'repairable_with_current_sources': True}]}
    if stage == 'revise':
        return {'current_status': [{'target_id': context['draft_to_revise']['current_status'][0]['target_id'],
                    'finding_ids': [context['findings'][0]['finding_id']], 'reason': '补入患者功能记录。',
                    'replacement': {'statement': source['P0006'], 'p_refs': ['P0006']}}]}
    if stage == 're_review':
        return {'findings': [], 'resolved_finding_ids': [context['prior_findings'][0]['finding_id']]}
    if stage == 'pharmacy_delta':
        return {'checks': [{'target': row['id'], 'status': 'unreviewed', 'assessment': '合成规则未覆盖新组分。',
                            'p_refs': row['p_refs']} for row in context['pharmacy_targets']]}
    raise AssertionError(stage)


def add_chair_target(stage, number, body, ctx, value):
    if stage == 'orchestrator':
        value['actions'].append({'action_key': 'inventory', 'action': '核实新提出组分', 'rationale': '模拟药学增量。',
            'kind': 'supportive', 'intent': 'conditional', 'p_refs': ['P0007'],
            'components': [{'name': 'Inkwing', 'route': 'oral', 'formulation': 'tablet'}]})
    return value


def envelope(body, value, call_no, *, finish='tool_calls', raw=None, wrong_function=False):
    args = json.dumps(value, ensure_ascii=False) if raw is None else raw
    name = body['tools'][0]['function']['name']
    usage = {'prompt_tokens': len(json.dumps(body, ensure_ascii=False).encode()) // 4 + 1,
             'completion_tokens': len(args.encode()) // 4 + 1}
    return httpx.Response(200, headers={'x-request-id': f'offline-request-{call_no}'}, json={
        'id': f'offline-completion-{call_no}', 'model': body['model'], 'usage': usage,
        'choices': [{'finish_reason': finish, 'message': {'tool_calls': [{'function': {
            'name': 'wrong_request' if wrong_function else name, 'arguments': args}}]}}]})


class WorkflowGateway:
    def __init__(self, monkeypatch, inject=None):
        self.inject = inject
        self.bodies = []
        self.counts = Counter()
        self.prompts = {(PROMPTS / filename).read_text().rstrip(): stage for stage, filename in ROLES.items()}
        self.prompts[(PROMPTS / 'roles/molecular_pathology_grouped.md').read_text().rstrip()] = 'molecular_pathology'
        monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(self.handle))

    async def handle(self, request):
        assert request.method == 'POST' and request.url.host == 'workflow.invalid'
        body = json.loads(request.content)
        context = json.JSONDecoder().raw_decode(body['messages'][1]['content'])[0]
        instruction = body['messages'][0]['content'].removeprefix(KIMI_TOOL_INSTRUCTION)
        if instruction.rstrip() == (PROMPTS / 'supplement_evidence.md').read_text().rstrip():
            return envelope(body, {'queries': []}, len(self.bodies) + 1)
        stage = self.prompts[instruction.removesuffix('\n\n' + SOURCE_FACTS).rstrip()]
        if stage == 'evidence_auditor' and 'prior_findings' in context:
            stage = 're_review'
        self.bodies.append((stage, body, context))
        self.counts[stage] += 1
        value = reply(stage, context)
        if stage == 'molecular_pathology':
            properties = body['tools'][0]['function']['parameters']['properties']
            if 'specialty_details' not in properties and 'patient_findings' in properties:
                value.pop('specialty_details')
                value['patient_findings'] = [{'p_refs': ['P0002']}]
        if self.inject:
            changed = self.inject(stage, self.counts[stage], body, context, value)
            if isinstance(changed, httpx.Response):
                return changed
            if changed is not None:
                value = changed
        return envelope(body, value, len(self.bodies))


def run_fixture(root, *, source=None, provider=None, settings=None):
    settings = settings or MultiConfig(api_base='https://workflow.invalid/v1', reasoning_effort='low',
                                       external_tools=[], active_evidence=False, guideline_manifest=str(FIXTURES / 'manifest.json'),
                                       chair_interface='legacy', upstream_interface='legacy')
    provider = provider or StageBoyue(settings, api_key='offline-placeholder')
    return run_mdt(source or (FIXTURES / 'patient.txt').read_bytes(), settings, provider=provider,
                   output_root=root, clinical_as_of='2031-04-04', knowledge_cutoff='2031-04-04')
