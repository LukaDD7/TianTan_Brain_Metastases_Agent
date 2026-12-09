import json
import ssl

import httpx
import pytest

from mdt_v10 import http
from mdt_v10.models import EvidenceCandidate
from mdt_v10_multi.evidence import EvidenceRegistry
from mdt_v10_multi.models import ClinicalRoles
from mdt_v10_multi.pipeline import run_mdt

from test_execution import PATIENT, ScriptedProvider, config, read


def manifest(root, marker):
    root.mkdir()
    chapters = ['shared', *ClinicalRoles]
    entries = []
    for role in chapters:
        path = root / f'{role}.md'
        path.write_text(f'# {role}\n\n{role} SOURCE {marker} with a synthetic 6 Gy text.\n')
        entries.append({'corpus_id': role, 'tier': 'practice', 'title': role,
                        'published_at': '2025-01-01', 'text_path': path.name})
    path = root / 'manifest.json'
    path.write_text(json.dumps({'corpora': entries}))
    return path


class PlannedProvider(ScriptedProvider):
    def reply(self, stage, context):
        result = super().reply(stage, context)
        if stage == 'prepare':
            result['evidence_tasks'] = [{'role': role, 'query': role, 'corpus_ids': [role], 'provider': 'guideline'}
                                        for role in ['shared', *ClinicalRoles]]
        elif stage in ClinicalRoles:
            visible = [row for row in context['evidence'] if row['title'].startswith(stage)]
            if visible:
                result['assessment'][0]['e_refs'] = [visible[0]['id']]
        return result


def test_stage_views_freeze_and_no_cross_case_reuse(tmp_path):
    view_sizes = {}
    for marker in ('Alpha', 'Beta'):
        provider = PlannedProvider()
        settings = config(guideline_manifest=str(manifest(tmp_path / marker, marker)))
        result = run_mdt(PATIENT + marker.encode(), settings, output_root=tmp_path / 'results', provider=provider)
        evidence = read(result, 'sources/evidence.json')
        assert len(evidence) == 7 and all('SOURCE ' + marker in row['excerpt'] for row in evidence)
        contexts = {stage: context for stage, _, context, _ in provider.requests}
        assert result.tool_calls <= 40
        for role in ClinicalRoles[:3]:
            assert {row['title'].split(' — ')[0] for row in contexts[role]['evidence']} == {'shared', role}
        for role in ('neurosurgery', 'radiation'):
            assert {row['title'].split(' — ')[0] for row in contexts[role]['evidence']} == {'shared', role, *ClinicalRoles[:3]}
        assert contexts['orchestrator']['evidence'] == contexts['evidence_auditor']['evidence']
        assert {row['id'] for row in contexts['orchestrator']['evidence']} == {row['id'] for row in evidence}
        view_sizes[marker] = len(contexts['orchestrator']['evidence'])
    assert view_sizes == {'Alpha': 7, 'Beta': 7}


def test_registry_append_only_identity_and_snapshot():
    registry = EvidenceRegistry()
    candidate = EvidenceCandidate(source_type='guideline', title='synthetic', locator='guide#window', excerpt='fixture text')
    first = registry.register(candidate)
    first.excerpt = 'mutated by consumer'
    assert registry.register(candidate).id == 'E0001'
    other = candidate.model_copy(update={'locator': 'guide-v2#window'})
    assert registry.register(other).id == 'E0002'
    snapshot = registry.freeze()
    assert registry.duplicated_sources == 1 and snapshot[0].excerpt == 'fixture text'
    snapshot[0].excerpt = 'mutated snapshot'
    assert registry.items[0].excerpt == 'fixture text'
    with pytest.raises(RuntimeError, match='frozen'):
        registry.register(candidate)


def candidate(name='pemetrexed', route='intravenous'):
    return {'name': name, 'route': route, 'formulation': None}


def action(*components, procedure=None, action_id=None):
    result = {'action': 'Synthetic fixture option', 'rationale': 'Fixture only', 'kind': 'surgery' if procedure else 'systemic',
              'intent': 'conditional', 'p_refs': ['P0001'], 'components': list(components), 'procedure': procedure}
    if action_id is not None:
        result['action_id'] = action_id
    return result


class MedicationProvider(PlannedProvider):
    def reply(self, stage, context):
        result = super().reply(stage, context)
        if stage == 'prepare':
            result['actual_medications'] = [{'component': candidate('levetiracetam', 'oral'), 'status': 'current',
                                              'actual_use': 'Fixture current medication', 'p_refs': ['P0002']}]
        if stage == 'primary_oncology':
            result['proposed_actions'] = [action(candidate(), candidate('carboplatin'))]
        if stage == 'molecular_pathology':
            result['proposed_actions'] = [action(candidate('osimertinib', 'oral'))]
        if stage == 'neurosurgery':
            result['proposed_actions'] = [action(procedure='synthetic biopsy')]
        if stage == 'orchestrator':
            result['actions'] = [action(candidate(), candidate('carboplatin'))]
            result['no_action_reason'] = None
        return result


def test_pharmacy_sees_complete_components_and_only_matching_source_versions(tmp_path, monkeypatch):
    sent = []

    def request(method, url, **kwargs):
        assert url == 'https://api.fda.gov/drug/label.json' and method == 'GET'
        search = kwargs['params']['search']
        drug = search.split('"')[1].casefold()
        sent.append(drug)
        route = 'ORAL' if drug in {'osimertinib', 'levetiracetam'} else 'INTRAVENOUS'
        labels = [
            {'set_id': 'wrong-route', 'openfda': {'route': ['TOPICAL'], 'generic_name': [drug]},
             'effective_time': '20240101', 'drug_interactions': ['Invalid example.']},
            {'set_id': 'future', 'openfda': {'route': [route], 'generic_name': [drug]},
             'effective_time': '20280101', 'drug_interactions': ['Future example.']},
            {'set_id': drug, 'openfda': {'route': [route], 'generic_name': [drug]}, 'effective_time': '20250101',
             'drug_interactions': ['Synthetic exact interaction source.']},
        ]
        return httpx.Response(200, json={'results': labels})

    monkeypatch.setattr(http, 'request', request)
    provider = MedicationProvider()
    settings = config(guideline_manifest=str(manifest(tmp_path / 'guides', 'meds')), external_tools=['label'])
    result = run_mdt(PATIENT, settings, output_root=tmp_path, provider=provider, knowledge_cutoff='2025-12-31')
    assert set(sent) == {'levetiracetam', 'pemetrexed', 'carboplatin', 'osimertinib'}
    pharmacy = next(context for stage, _, context, _ in provider.requests if stage == 'oncology_pharmacy')
    assert [target['kind'] for target in pharmacy['pharmacy_targets']] == [
        'actual_medication', 'component', 'component', 'combination', 'component', 'procedure']
    labels = [row for row in pharmacy['evidence'] if row['source_type'] == 'label']
    assert len(labels) == 4 and all('version=20250101' in row['locator'] for row in labels)
    assert read(result, 'drafts/initial.json')['actions'][0]['pharmacy_review_status'] == 'unreviewed'
    assert len(read(result, 'roles/oncology_pharmacy/output.json')['specialty_details']['checks']) == 6
    assert sum(row['http'] for row in read(result, 'execution.json')['tool_operations']) == 4
    assert '影像科独立评估' in (result.run_dir / 'report.md').read_text()


def test_observe_retries_interrupted_label_read_and_registers_one_source(tmp_path, monkeypatch):
    from mdt_v10_multi import transport
    from mdt_v10_multi.pharmacy import PharmacyTarget
    from mdt_v10_multi.pipeline import Run

    requests, delays = [], []

    def handle(request):
        assert request.method == 'GET' and request.url.host == 'api.fda.gov'
        assert request.extensions['timeout']['read'] == http.IDLE_TIMEOUT_SECONDS
        requests.append(str(request.url))
        if len(requests) <= 4:
            raise httpx.ReadError('synthetic interrupted read', request=request)
        return httpx.Response(200, json={'results': [
            {'set_id': 'fixture', 'openfda': {'route': ['ORAL'], 'generic_name': ['levetiracetam']},
             'effective_time': '20250101', 'drug_interactions': ['Synthetic interaction source.']}]})

    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(handle))
    monkeypatch.setattr(transport.time, 'sleep', delays.append)
    settings = config(budget_mode='observe', external_tools=['label'])
    run = Run(settings, tmp_path, ScriptedProvider(), input_bytes=PATIENT,
              clinical_as_of=None, knowledge_cutoff=None)
    target = PharmacyTarget(id='fixture', kind='component', context='levetiracetam', p_refs=['P0001'],
                            components=[candidate('levetiracetam', 'oral')])
    run.retrieval.labels([target])
    run.retrieval.labels([target])
    assert len(requests) == 5 and requests == [requests[0]] * 5 and len(delays) == 4
    tools = read(run, 'execution.json')['tool_operations']
    assert [row['transport']['failure_kind'] for row in tools] == ['ReadError'] * 4 + [None]
    assert [row['transport']['retry_decision'] for row in tools] == ['retry'] * 4 + ['none']
    assert [row.id for row in run.retrieval.registry.items] == ['E0001']
    assert [(row.outcome, row.e_refs) for row in run.retrieval.records] == [
        ('read', ['E0001']), ('reused', ['E0001'])]


def test_label_lookup_distinguishes_paclitaxel_formulations_and_historical_versions(tmp_path, monkeypatch):
    from mdt_v10_multi.models import DrugComponent
    from mdt_v10_multi.pipeline import Run

    def label(set_id, effective, form):
        return {'set_id': set_id, 'effective_time': effective,
                'openfda': {'generic_name': ['PACLITAXEL'], 'route': ['INTRAVENOUS']},
                'dosage_forms_and_strengths': [form], 'warnings_and_cautions': ['Synthetic fixture.']}

    sent = []

    def request(method, url, **kwargs):
        sent.append(kwargs['params']['search'])
        return httpx.Response(200, json={'results': [
            label('future', '20220101', 'Paclitaxel formulated as albumin-bound particles.'),
            label('ordinary', '20210101', 'Paclitaxel solution for intravenous infusion.'),
            label('albumin', '20210101', 'Paclitaxel formulated as albumin-bound particles.'),
        ]})

    monkeypatch.setattr(http, 'request', request)
    run = Run(config(external_tools=['label']), tmp_path, ScriptedProvider(), input_bytes=PATIENT,
              clinical_as_of=None, knowledge_cutoff='2021-12-31')
    for name, set_id in (('nab-paclitaxel', 'albumin'), ('paclitaxel', 'ordinary')):
        sources, outcome, _ = run.retrieval._label(DrugComponent(name=name, route='iv'), 'oncology_pharmacy')
        assert outcome == 'read'
        assert sources[0].locator.startswith(f'openFDA:set_id={set_id};version=20210101')
    assert all('effective_time:[19000101 TO 20211231]' in search for search in sent)
    assert 'dosage_forms_and_strengths:"albumin-bound"' in sent[0]
    assert 'dosage_forms_and_strengths' not in sent[1]


@pytest.mark.parametrize('temporary', [False, True])
def test_observe_reuses_permanent_public_failure_across_roles(tmp_path, monkeypatch, temporary):
    from mdt_v10_multi.evidence import HTTPBudget
    from mdt_v10_multi.pipeline import Run

    requests = []

    def handle(request):
        requests.append(request)
        if len(requests) == 1:
            if temporary:
                return httpx.Response(503)
            raise httpx.ConnectError('synthetic certificate failure') from ssl.SSLCertVerificationError(
                'synthetic certificate verification failed')
        return httpx.Response(200, json={'esearchresult': {'idlist': []}})

    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(handle))
    settings = config(budget_mode='observe', external_tools=['pubmed'], max_transport_retries=0)
    run = Run(settings, tmp_path, ScriptedProvider(), input_bytes=PATIENT,
              clinical_as_of=None, knowledge_cutoff=None)
    source = run.retrieval.source
    with pytest.raises(http.HTTPRequestError) as first:
        source.read_pubmed(['brain metastases'], HTTPBudget(run.budget, 'prepare'), None)
    later = HTTPBudget(run.budget, 'imaging')
    if temporary:
        assert source.read_pubmed(['brain metastases'], later, None) == ([], [])
    else:
        with pytest.raises(http.HTTPRequestError) as repeated:
            source.read_pubmed(['brain metastases'], later, None)
        assert repeated.value is first.value
    tools = read(run, 'execution.json')['tool_operations']
    assert len(requests) == len(tools) == (2 if temporary else 1)
    assert tools[0]['transport']['retry_decision'] == ('request_retry_limit' if temporary else 'non_retryable')


def test_chinese_drug_and_form_reuse_the_exact_public_label_identity(tmp_path, monkeypatch):
    from mdt_v10_multi.evidence import label_identity, matches_label_form
    from mdt_v10_multi.models import DrugComponent

    assert label_identity(DrugComponent(name='Vegzelma', route='IV'))[0] != 'bevacizumab'
    assert not matches_label_form('capsule', 'Capsule-shaped film-coated tablets.')
    assert not matches_label_form('solution for injection', 'Suspension for injection. Use saline solution to flush.')

    class ChineseMedicationProvider(ScriptedProvider):
        def reply(self, stage, context):
            result = super().reply(stage, context)
            if stage == 'prepare':
                result['actual_medications'] = [
                    {'component': {'name': name, 'route': route, 'formulation': form}, 'status': 'historical',
                     'actual_use': 'Synthetic fixture.', 'p_refs': [ref],
                     'historical_relevance': 'Prior capecitabine exposure limits current fluoropyrimidine reuse.'}
                    for name, route, form, ref in [('卡培他滨', '口服', '片剂', 'P0001'),
                                                  ('capecitabine', 'oral', 'tablet', 'P0002')]
                ]
            return result

    sent = []

    def request(method, url, **kwargs):
        sent.append(kwargs['params']['search'])
        assert sent[-1] == '(openfda.generic_name.exact:"CAPECITABINE") AND openfda.route.exact:"ORAL"'
        base = {'openfda': {'route': ['ORAL'], 'generic_name': ['CAPECITABINE']}, 'effective_time': '20250101',
                'drug_interactions': ['Synthetic fixture.']}
        return httpx.Response(200, json={'results': [
            {**base, 'set_id': 'wrong-form', 'dosage_forms_and_strengths': ['Capsules.']},
            {**base, 'set_id': 'correct-form', 'dosage_forms_and_strengths': ['x' * 300 + ' Tablets, film-coated.']},
        ]})

    monkeypatch.setattr(http, 'request', request)
    result = run_mdt(PATIENT, config(budget_mode='observe', external_tools=['label']), output_root=tmp_path,
                     provider=ChineseMedicationProvider())
    assert len(sent) == 1
    assert [item.locator.split(';', 1)[0] for item in result.report.evidence] == ['openFDA:set_id=correct-form']
    assert 'Tablets, film-coated.' in result.report.evidence[0].excerpt
    coverage = [row for row in read(result, 'sources/retrieval.json') if row['provider'] == 'openfda']
    # Both P0001 (Chinese name) and P0002 (English name) are deduped into one medication target.
    assert [(row['outcome'], sorted(row['p_refs']), row['e_refs']) for row in coverage] == [
        ('read', ['P0001', 'P0002'], ['E0001']),
    ]
    assert read(result, 'roles/prepare/output.json')['actual_medications'][0]['component']['name'] == '卡培他滨'


def test_pubmed_hit_without_original_abstract_is_not_evidence(tmp_path, monkeypatch):
    def request(method, url, **kwargs):
        if 'esearch' in url:
            assert 'patient-only-name' not in str(kwargs)
            return httpx.Response(200, json={'esearchresult': {'idlist': ['123']}})
        return httpx.Response(200, content=b'<PubmedArticleSet/>')

    monkeypatch.setattr(http, 'request', request)
    options = {'prepare': [{'evidence_tasks': [{'role': 'primary_oncology', 'query': 'patient-only-name',
                                               'provider': 'pubmed', 'external_terms': ['brain metastases']}]}]}
    result = run_mdt(PATIENT, config(external_tools=['pubmed']), output_root=tmp_path, provider=ScriptedProvider(options))
    rows = read(result, 'sources/retrieval.json')
    hit = next(row for row in rows if row['provider'] == 'pubmed')
    assert hit['outcome'] == 'search_hit_only' and not hit['e_refs']
    assert len(hit['tool_indices']) == 2
    assert not result.report.evidence


@pytest.mark.parametrize('search_id,article_id,expected', [
    ('30059262', '30059262', 'read'), ('30059262', '123', 'search_hit_only'), ('123', '123', 'read_failed'),
    ('30059262', None, 'search_hit_only'),
])
def test_exact_pubmed_source_checks_search_and_article_identity(tmp_path, monkeypatch, search_id, article_id, expected):
    sent = []
    def request(method, url, **kwargs):
        sent.append(kwargs['data'])
        if 'esearch' in url:
            assert kwargs['data']['term'] == '30059262[uid] AND ("1800/01/01"[Date - Publication] : "2025/12/31"[Date - Publication])'
            return httpx.Response(200, json={'esearchresult': {'idlist': [search_id]}})
        assert kwargs['data']['id'] == '30059262'
        primary_id = f'<PMID>{article_id}</PMID>' if article_id else ''
        article = (f'<PubmedArticleSet><PubmedArticle><MedlineCitation>{primary_id}<Article><ArticleTitle>Fixture</ArticleTitle>'
                   '<Abstract><AbstractText>Original abstract.</AbstractText></Abstract>'
                   '<Journal><JournalIssue><PubDate><Year>2018</Year><Month>Jul</Month></PubDate></JournalIssue></Journal></Article>'
                   '<CommentsCorrectionsList><CommentsCorrections><PMID>30059262</PMID></CommentsCorrections></CommentsCorrectionsList>'
                   '</MedlineCitation></PubmedArticle></PubmedArticleSet>')
        return httpx.Response(200, text=article)

    monkeypatch.setattr(http, 'request', request)
    plan = {'evidence_tasks': [{'role': 'primary_oncology', 'query': 'private fixture', 'provider': 'pubmed',
                                'external_terms': ['PMID:30059262']}]}
    result = run_mdt(PATIENT, config(external_tools=['pubmed']), output_root=tmp_path, knowledge_cutoff='2025-12-31',
                     provider=ScriptedProvider({'prepare': [plan]}))
    row, = [r for r in read(result, 'sources/retrieval.json') if r['provider'] == 'pubmed']
    assert row['outcome'] == expected and len(sent) == (1 if search_id == '123' else 2)
    assert bool(row['e_refs']) == (expected == 'read')
    if row['e_refs']:
        assert result.report.evidence[0].publication_date == '2018-07'


def test_multiple_catalogued_papers_use_union_and_keep_query_private(tmp_path, monkeypatch):
    def request(method, url, **kwargs):
        assert kwargs['data']['term'] == '(27959700[uid] OR 30059262[uid]) AND "AURA3"'
        return httpx.Response(200, json={'esearchresult': {'idlist': []}})
    monkeypatch.setattr(http, 'request', request)
    plan = {'evidence_tasks': [{'role':'primary_oncology','query':'private fixture','provider':'pubmed',
                                'external_terms':['PMID:30059262','AURA3','PMID:27959700']}]}
    result = run_mdt(PATIENT, config(external_tools=['pubmed']), output_root=tmp_path, provider=ScriptedProvider({'prepare':[plan]}))
    assert next(r for r in read(result, 'sources/retrieval.json') if r['provider']=='pubmed')['outcome']=='empty'


def test_unrelated_shared_paper_does_not_clear_pharmacy_targets(tmp_path):
    class UnsupportedCheck(MedicationProvider):
        def reply(self, stage, context):
            result = super().reply(stage, context)
            if stage == 'oncology_pharmacy':
                result['specialty_details']['checks'] = [
                    {'target': target['id'], 'status': 'reviewed', 'assessment': 'Unsourced fixture clearance.',
                     'p_refs': target['p_refs'], 'e_refs': [context['evidence'][0]['id']]}
                    for target in context['pharmacy_targets']]
            return result

    settings = config(guideline_manifest=str(manifest(tmp_path / 'guides', 'unrelated')))
    result = run_mdt(PATIENT, settings, output_root=tmp_path, provider=UnsupportedCheck())
    checks = read(result, 'roles/oncology_pharmacy/output.json')['specialty_details']['checks']
    # Actual medication reconciliation can reach 'reviewed' via P refs alone — no external evidence needed.
    # Component, combination and procedure checks must not be cleared by an unrelated shared guideline.
    assert checks and not any(item['e_refs'] for item in checks), 'unrelated evidence should not be cited'
    non_reconciliation = [c for c in checks if not c['target'].startswith('actual_medications/')]
    assert non_reconciliation and all(item['status'] == 'unreviewed' for item in non_reconciliation)


def test_pubmed_filters_date_before_selecting_and_requires_substantive_abstract(tmp_path, monkeypatch):
    def article(pmid, year, abstract):
        return (f'<PubmedArticle><MedlineCitation><PMID>{pmid}</PMID><Article>'
                f'<ArticleTitle>Fixture title</ArticleTitle><ArticleDate><Year>{year}</Year><Month>01</Month><Day>01</Day>'
                f'</ArticleDate><Abstract><AbstractText Label="RESULTS">{abstract}</AbstractText></Abstract></Article>'
                '</MedlineCitation></PubmedArticle>')

    def request(method, url, **kwargs):
        if 'esearch' in url:
            return httpx.Response(200, json={'esearchresult': {'idlist': ['123', '234', '345']}})
        data = ('<PubmedArticleSet>' + article(123, 2025, '') + article(234, 2029, 'Future text.')
                + article(345, 2025, 'In-scope result text.') + '</PubmedArticleSet>')
        return httpx.Response(200, content=data.encode())

    monkeypatch.setattr(http, 'request', request)
    options = {'prepare': [{'evidence_tasks': [{'role': 'primary_oncology', 'query': 'fixture',
                                               'provider': 'pubmed', 'external_terms': ['brain metastases']}]}]}
    result = run_mdt(PATIENT, config(external_tools=['pubmed']), output_root=tmp_path, provider=ScriptedProvider(options),
                     knowledge_cutoff='2026-12-31')
    assert [row.locator for row in result.report.evidence] == ['PMID:345#abstract']


@pytest.mark.parametrize(('variant', 'echo', 'expect_requests', 'has_source'), [
    ('NSCLC EGFR L858R 未检出', 'EGFR', 0, False),
    ('乳腺癌 EGFR L858R 阳性', 'EGFR', 0, False),
    ('NSCLC EGFR L858R 阳性', 'ROS1', 1, False),
    ('NSCLC EGFR L858R 阳性', 'EGFR', 1, True),
])
def test_oncokb_requires_sourced_variant_and_matching_response(tmp_path, monkeypatch, variant, echo, expect_requests, has_source):
    sent = []

    def request(method, url, **kwargs):
        sent.append(kwargs['params'])
        return httpx.Response(200, json={'geneExist': True, 'variantExist': True, 'dataVersion': 'fixture',
            'query': {'hugoSymbol': echo, 'alteration': 'L858R', 'tumorType': 'NSCLC'}, 'oncogenic': 'Fixture'})

    monkeypatch.setenv('ONCOKB_API_KEY', 'fixture')
    monkeypatch.setattr(http, 'request', request)
    task = {'role': 'molecular_pathology', 'provider': 'oncokb', 'query': 'variant fixture', 'p_refs': ['P0001'],
            'molecular': {'gene': 'EGFR', 'alteration': 'L858R', 'tumor_type': 'Non-Small Cell Lung Cancer'}}
    provider = ScriptedProvider({'prepare': [{'evidence_tasks': [task]}]})
    result = run_mdt(variant.encode(), config(external_tools=['oncokb']), output_root=tmp_path, provider=provider)
    assert len(sent) == expect_requests
    assert bool(result.report.evidence) == has_source


@pytest.mark.parametrize(('source', 'echo', 'expected_calls', 'has_evidence'), [
    ('G12Vfs', 'G12V', 0, False), ('G12V', 'G12Vfs', 1, False), ('G12V', 'p.G12V', 1, True),
])
def test_oncokb_g12v_distinguishes_substitution_from_frameshift(tmp_path, monkeypatch, source, echo,
                                                             expected_calls, has_evidence):
    sent = []

    def request(method, url, **kwargs):
        sent.append(kwargs['params'])
        return httpx.Response(200, json={'geneExist': True, 'variantExist': True, 'oncogenic': 'Fixture',
            'query': {'hugoSymbol': 'KRAS', 'alteration': echo, 'tumorType': 'NSCLC'}})

    monkeypatch.setenv('ONCOKB_API_KEY', 'fixture')
    monkeypatch.setattr(http, 'request', request)
    prepare = {'evidence_tasks': [{'role': 'molecular_pathology', 'provider': 'oncokb', 'query': 'variant fixture',
                                   'p_refs': ['P0001'], 'molecular': {'gene': 'KRAS', 'alteration': 'G12V',
                                   'tumor_type': 'Non-Small Cell Lung Cancer'}}]}
    result = run_mdt(f'Synthetic NSCLC KRAS {source}'.encode(), config(budget_mode='observe', external_tools=['oncokb']),
                     output_root=tmp_path, provider=ScriptedProvider({'prepare': [prepare]}))
    assert len(sent) == expected_calls
    assert any(row.source_type == 'database' for row in result.report.evidence) == has_evidence
