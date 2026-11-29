import json
import pytest
from core.evidence_policy import evidence_context, validate_context, bind_evidence_tool
from core.evidence_receipts import ReceiptStore, fetch_evidence_receipt, bind_claim_receipts, list_run_receipts, validate_receipt
from skills.evidence_reliability.scripts.handoff import receipt_handle, resolve_handle, envelope
from skills.evidence_reliability.scripts.identity import reconcile_drug
from skills.evidence_reliability.scripts.report import audit_metrics, fact_ledger


def context(scope='pharmacy'):
    ctx=validate_context({'pharmacy_review_v1':True,'evidence_handoff_version':'1.0.0','receipt_run_id':'test'})
    ctx['_receipt_store']=ReceiptStore(ctx,'test/'+scope)
    return ctx


def label(ctx):
    return ctx['_receipt_store'].record('pharmacy_label_lookup',{'drug_name':'pemetrexed'},json.dumps({
        'status':'success','result_version':'2.0.0','retrieval_status':'content_available',
        'identity':{'canonical_name':'pemetrexed','route':'intravenous','jurisdiction':'US'},
        'safety_sections':{'dosage_administration':'A'*105000,'warnings_precautions':'WARN'},
        'source_provenance':{'document_id':'test-label','source_sha256':'a'*64}}))


def test_large_label_has_bounded_handle_and_exact_section_pagination():
    ctx=context(); row=label(ctx);e=envelope(row,ctx)
    assert len(json.dumps(e))<3000 and 'A'*200 not in json.dumps(e)
    with evidence_context(ctx):
        one=json.loads(fetch_evidence_receipt(e['section_handles']['dosage_administration'],max_chars=6000))
        two=json.loads(fetch_evidence_receipt(e['section_handles']['dosage_administration'],offset=one['continuation_offset']))
        assert len(one['text'])==6000 and one['offset']==0 and two['offset']==6000
        assert json.loads(fetch_evidence_receipt(row['receipt_id'][:11]))['status']=='error'
        assert json.loads(fetch_evidence_receipt(e['section_handles']['dosage_administration'],offset=105001))['status']=='error'
        claim={'claim':'synthetic transport assertion','evidence_handle':one['evidence_handle']}
        assert not bind_claim_receipts([claim],ctx['_receipt_store'].rows(),ctx)
        assert claim['source_core_summary']==one['text'] and claim['verified'] is False


def test_directory_finds_success_and_metadata_cannot_be_cited():
    ctx=context();row=label(ctx)
    with evidence_context(ctx):
        found=json.loads(list_run_receipts('pharmacy_label_lookup','培美曲塞','success'))
        assert found['receipts'][0]['evidence_receipt_id']==row['receipt_id']
    claim={'claim':'unread label','evidence_handle':receipt_handle(row)}
    assert bind_claim_receipts([claim],ctx['_receipt_store'].rows(),ctx)[0]['reason'].startswith('read_label')


def test_duplicate_persisted_receipt_rows_remain_one_logical_handle():
    ctx=context(); row=label(ctx)
    with evidence_context(ctx):
        read=json.loads(fetch_evidence_receipt(receipt_handle(row)+':section:warnings_precautions'))
    claim={'claim':'synthetic label warning','evidence_handle':read['evidence_handle']}
    rows=ctx['_receipt_store'].rows()
    read_row=next(row for row in rows if row['tool_name']=='fetch_evidence_receipt')

    assert bind_claim_receipts([claim],[*rows,dict(read_row)],ctx)==[]
    assert claim['source_core_summary']=='WARN'


def test_duplicate_receipts_do_not_authorize_missing_handle_recovery():
    ctx=context()
    row=ctx['_receipt_store'].record('cns_drug_db_skill',{'drug_name':'synthetic'},json.dumps({
        'status':'success','text':'actual local result'}))
    claim={'claim':'synthetic local fact','tool_name':'cns_drug_db_skill',
           'tool_args':{'drug_name':'synthetic'}}

    findings = bind_claim_receipts([claim],[row,dict(row)],ctx)
    assert [finding['reason'] for finding in findings] == ['missing_execution_handle']
    assert 'evidence_handle' not in claim


def test_failed_label_receipt_directs_agent_to_disclosure_not_clinical_citation():
    ctx=context()
    row=ctx['_receipt_store'].record('pharmacy_label_lookup',{'drug_name':'unavailable'},json.dumps({
        'status':'error','retrieval_status':'error','reason':'no_hits','safety_sections':{},
        'attempts':[{'source':'DailyMed','request_ok':False,'error':'fixture network outage'}]}))
    view=envelope(row,ctx)
    assert view['attempts'][0]['error']=='fixture network outage'

    findings=bind_claim_receipts([{'claim':'No label was retrieved; no dose rule is asserted.',
                                   'evidence_handle':receipt_handle(row)}],[row],ctx)

    assert findings[0]['reason']=='retrieval_failure_is_not_clinical_evidence'
    assert 'evidence_obligations' in findings[0]['recovery']
    assert 'remove this CitedClaim' in findings[0]['recovery']


def test_failed_label_attempts_have_an_independent_transport_bound():
    ctx = context()
    attempts = [{
        'source': 'DailyMed', 'query': 'q' * 900, 'request_ok': False,
        'error': 'e' * 900, 'unexpected_bulk': 'x' * 10000,
    } for _ in range(1000)]
    row = ctx['_receipt_store'].record(
        'pharmacy_label_lookup', {'drug_name': 'unavailable'}, json.dumps({
            'status': 'error', 'retrieval_status': 'error', 'safety_sections': {},
            'attempts': attempts,
        }))
    view = envelope(row, ctx)
    assert len(view['attempts']) == 24
    assert view['attempts_omitted'] == 976
    assert len(view['attempts'][0]['error']) == 500
    assert 'unexpected_bulk' not in json.dumps(view)
    assert len(json.dumps(view)) < 40000
    assert not view['read_required'] and 'next_read' not in view


def test_failed_label_raw_read_cannot_be_verified_by_citation_replay():
    from nodes.node_citation_verify.scripts.verify_citations import verify_citations
    ctx = context()
    row = ctx['_receipt_store'].record(
        'pharmacy_label_lookup', {'drug_name': 'carboplatin'}, json.dumps({
            'status': 'blocked_by_policy', 'retrieval_status': 'error',
            'reason': 'label_date_outside_or_unknown_at_knowledge_cutoff',
            'identity': {'canonical_name': 'carboplatin', 'route': 'intravenous'},
            'safety_sections': {}}))
    view = envelope(row, ctx)
    assert not view['read_required'] and 'next_read' not in view
    assert 'evidence_obligation' in view['read_instruction']
    with evidence_context(ctx):
        read = json.loads(fetch_evidence_receipt(receipt_handle(row)))
        read_row = next(item for item in ctx['_receipt_store'].rows()
                        if item['receipt_id'] == read['evidence_receipt_id'])
        claim = {
            'claim_id': 'ph_blocked', 'claim': 'synthetic unsupported positive claim',
            'citation': 'synthetic label', 'evidence_level': 'Level 1',
            'evidence_handle': read['evidence_handle'],
            'evidence_receipt_id': read['evidence_receipt_id'],
            'tool_name': 'fetch_evidence_receipt',
            'tool_args': json.loads(read_row['tool_args_json']),
        }
        _, verified, failed, _ = verify_citations(
            [claim], evidence_receipts=ctx['_receipt_store'].rows())
    assert verified == 0 and failed == 1
    assert claim['verified'] is False
    assert claim['physical_replay_status'] == 'failed'
    assert claim['verification_warning'] == 'parent_receipt_has_no_successful_evidence'


def test_successful_normalization_read_requires_withdrawal_not_repeated_source_repair():
    from nodes.node_citation_verify.scripts.verify_citations import verify_citations
    from skills.molecular_evidence_tools.scripts.api_tools import normalize_drug_name_skill

    ctx = context()
    parent = ctx['_receipt_store'].record(
        'normalize_drug_name_skill', {'drug_name': '依沃西单抗'},
        normalize_drug_name_skill('依沃西单抗'))
    with evidence_context(ctx):
        read = json.loads(fetch_evidence_receipt(receipt_handle(parent)))
        claim = {
            'claim_id': 'ph_ivi_identity',
            'claim': '依沃西单抗的规范名为 ivonescimab，为 PD-1/VEGF-A 双特异性抗体。',
            'citation': 'normalize_drug_name_skill（依沃西单抗）',
            'evidence_handle': read['evidence_handle'],
            'evidence_level': '工具命名规范化结果（非临床疗效证据）',
        }
        findings = bind_claim_receipts([claim], ctx['_receipt_store'].rows(), ctx)
        updated, verified, failed, skipped = verify_citations(
            [dict(claim)], evidence_receipts=ctx['_receipt_store'].rows())

    reason = 'normalization_metadata_is_not_clinical_evidence'
    assert findings[0]['reason'] == reason
    assert 'withdraw_claim_ids' in findings[0]['recovery']
    assert 'Do not read or query this receipt again' in findings[0]['recovery']
    assert updated[0]['physical_replay_status'] == 'failed'
    assert updated[0]['verification_warning'] == reason
    assert (verified, failed, skipped) == (0, 1, 0)


def test_direct_normalization_handle_cannot_bypass_read_parent_policy():
    ctx = context()
    parent = ctx['_receipt_store'].record(
        'normalize_drug_name_skill', {'drug_name': '依沃西单抗'}, json.dumps({
            'status': 'success', 'normalization_status': 'matched_alias',
            'canonical_drug_name': 'ivonescimab',
        }))

    findings = bind_claim_receipts([{
        'claim_id': 'ph_ivi_identity', 'claim': 'canonical name is ivonescimab',
        'evidence_handle': receipt_handle(parent),
    }], ctx['_receipt_store'].rows(), ctx)

    assert [finding['reason'] for finding in findings] == [
        'normalization_metadata_is_not_clinical_evidence']


def test_legacy_direct_normalization_handle_is_also_not_clinical_evidence():
    ctx = validate_context({'receipt_run_id': 'test'})
    store = ReceiptStore(ctx, 'test/pharmacy')
    ctx['_receipt_store'] = store
    parent = store.record(
        'normalize_drug_name_skill', {'drug_name': '依沃西单抗'}, json.dumps({
            'status': 'success', 'normalization_status': 'matched_alias',
            'canonical_drug_name': 'ivonescimab',
        }))

    findings = bind_claim_receipts([{
        'claim_id': 'ph_ivi_identity', 'claim': 'canonical name is ivonescimab',
        'evidence_handle': parent['receipt_id'],
    }], store.rows(), ctx)

    assert [finding['reason'] for finding in findings] == [
        'normalization_metadata_is_not_clinical_evidence']


def test_patient_observation_cannot_override_an_external_handle_binding_failure():
    from nodes.node_citation_verify.scripts.verify_citations import verify_citations
    ctx = context()
    parent = label(ctx)
    external = {
        'claim_id': 'patient_with_external_handle', 'claim': 'synthetic patient observation',
        'citation': 'patient_record/N/A', 'citation_type': 'patient_record', 'evidence_level': 'N/A',
        'tool_name': 'patient_record', 'tool_args': {},
        'evidence_handle': receipt_handle(parent),
    }
    direct = {
        'claim_id': 'direct_patient_observation', 'claim': 'synthetic direct observation',
        'citation': 'patient_record/N/A', 'citation_type': 'patient_record', 'evidence_level': 'N/A',
        'tool_name': 'patient_record', 'tool_args': {},
    }
    with evidence_context(ctx):
        updated, verified, failed, skipped = verify_citations(
            [external, direct], evidence_receipts=ctx['_receipt_store'].rows())
    assert external['verified'] is False
    assert external['physical_replay_status'] == 'failed'
    assert external['verification_warning'] == 'read_label_section_then_cite_returned_evidence_handle'
    assert direct['verified'] is True
    assert (verified, failed, skipped) == (1, 1, 0)


def test_success_reuse_and_bounded_failure_retry_do_not_cache_events_as_evidence():
    ctx=context();calls=[]
    def transport(query: str='x'):
        """Local deterministic transport exercise."""
        calls.append(query)
        return json.dumps({'status':'success','hits':[{'text':'actual result'}]})
    bound=bind_evidence_tool(transport,ctx)
    # Use an allowed tool name, preserving the concrete local dependency.
    transport.__name__='search_evidence';bound=bind_evidence_tool(transport,ctx)
    with evidence_context(ctx):
        a=json.loads(bound());b=json.loads(bound())
    assert len(calls)==1 and a['evidence_receipt_id']==b['evidence_receipt_id'] and b['reused']
    def failure(query: str='fail'):
        """Local failing transport exercise."""
        calls.append(query);return '{"status":"error","reason":"timeout"}'
    failure.__name__='search_evidence';bound=bind_evidence_tool(failure,ctx)
    for _ in range(4):bound()
    assert calls.count('fail')==2


@pytest.mark.parametrize(("tool_name", "empty_result", "recovered_result"), [
    (
        "search_evidence",
        {"status": "success", "hits": []},
        {"status": "success", "hits": [{"text": "recovered guideline hit"}]},
    ),
    (
        "oncokb_query_skill",
        {
            "status": "success", "result_class": "no_oncokb_annotation",
            "oncogenic": "Unknown", "therapy_options": [],
        },
        {
            "status": "success", "result_class": "biological_annotation_only",
            "oncogenic": "Unknown", "therapy_options": [],
        },
    ),
])
def test_restored_empty_receipt_does_not_block_a_real_recovery_query(
        tool_name, empty_result, recovered_result):
    ctx = context()
    scope = ctx['_receipt_store'].scope_id
    historical = ctx['_receipt_store'].record(
        tool_name, {"query": "x"}, empty_result)
    ctx['_receipt_store'] = ReceiptStore(
        ctx, scope, existing=ctx['_receipt_store'].rows())
    calls = []

    def recovery(query: str = "x"):
        calls.append(query)
        return json.dumps(recovered_result)

    recovery.__name__ = tool_name
    bound = bind_evidence_tool(recovery, ctx)
    with evidence_context(ctx):
        result = json.loads(bound())

    assert calls == ["x"]
    assert result["reused"] is False
    assert result["evidence_receipt_id"] != historical["receipt_id"]
    if tool_name == "search_evidence":
        assert result["hits"][0]["text"] == "recovered guideline hit"
    else:
        assert result["result_class"] == "biological_annotation_only"


def test_handles_reject_tampering_ambiguous_hits_and_foreign_owner():
    ctx=context();row=label(ctx);other=context('other')
    claim={'claim':'foreign','evidence_handle':receipt_handle(row)}
    assert bind_claim_receipts([claim],[row],other)[0]['reason']=='claim_handle_owned_by_another_specialist'
    with pytest.raises(ValueError):resolve_handle([row],receipt_handle(row),{**ctx,'receipt_run_id':'different'})
    row['result_json']='{}';assert not validate_receipt(row,ctx)
    assert bind_claim_receipts([{'claim':'missing','verified':True}],[],ctx)[0]['reason']=='missing_execution_handle'


def test_passage_selection_and_missing_bindings_are_not_silently_accepted():
    ctx=context();row=ctx['_receipt_store'].record('search_evidence',{},json.dumps({'hits':[
        {'text':'first passage','provenance':{'document_id':'one'}},
        {'text':'second passage','provenance':{'document_id':'two'}}]}))
    claim={'claim':'select second','evidence_handle':receipt_handle(row)+':hit:2'}
    assert bind_claim_receipts([claim],[row],ctx)==[]
    assert claim['source_core_summary']=='second passage' and claim['source_provenance']['document_id']=='two'
    assert bind_claim_receipts([{'claim':'ambiguous','evidence_handle':receipt_handle(row)}],[row],ctx)


def test_identity_routes_components_and_real_wrong_drug():
    carb={'identity':{'canonical_name':'carboplatin','active_ingredients':['CARBOPLATIN'],'route':'INTRAVENOUS','jurisdiction':'US'}}
    assert reconcile_drug('卡铂静脉输注',carb,'静脉')['status']=='matched'
    assert reconcile_drug('培美曲塞',carb,'静脉')['status']=='mismatch'
    assert reconcile_drug('unknown product',carb)['status']=='needs_identity_review'
    assert reconcile_drug('卡铂',carb,'口服')['route_matches'] is False


def test_audit_arithmetic_detects_missing_duplicate_and_zero_claim_gaming():
    report={'claim_citations':[{'claim_id':'x','tool_name':'search_evidence','verified':True}]}
    item={'claim_id':'x','physical_traceability':True,'support_consistency':True,'semantic_support_status':'direct','patient_applicability':'applicable'}
    assert audit_metrics(report,{'audit_findings':[item]})['passed']
    assert not audit_metrics(report,{'evidence_grounding_rate':1,'audit_findings':[]})['passed']
    assert not audit_metrics(report,{'audit_findings':[item,item]})['passed']
    assert not audit_metrics({'claim_citations':[]},{'evidence_grounding_rate':1})['passed']


def test_patient_fact_ledger_keeps_dates_and_does_not_promote_old_values():
    quote='2022-08-15 ANC 1.31×10^9/L'
    result=fact_ledger(quote,{'fact_checks':[{'parameter':'neutrophils','status':'needs_recent_value','source_quote':quote,'observed_at':'2022-08-15'}]})
    assert result['facts'][0]['quote_matches_record'] and result['facts'][0]['current_value_confirmed'] is False


def test_available_partial_label_section_can_be_read_without_claiming_complete_label():
    ctx=context();row=ctx['_receipt_store'].record('pharmacy_label_lookup',{'drug_name':'pemetrexed'},json.dumps({
        'status':'partial','retrieval_status':'partial_content','safety_sections':{'dosage_administration':'Available original text'},
        'missing_sections':['warnings_precautions']}))
    with evidence_context(ctx):
        read=json.loads(fetch_evidence_receipt(receipt_handle(row)+':section:dosage_administration'))
        assert read['status']=='success' and read['original_retrieval_status']=='partial_content'
        claim={'claim':'partial source','evidence_handle':read['evidence_handle']}
        assert bind_claim_receipts([claim],ctx['_receipt_store'].rows(),ctx)==[]
        assert json.loads(fetch_evidence_receipt(receipt_handle(row)+':section:warnings_precautions'))['status']=='error'


def test_query_name_and_active_ingredient_cannot_override_contradictory_product():
    result={'identity':{'canonical_name':'pemetrexed','active_ingredients':['CARBOPLATIN'],'route':'intravenous','product':'PEMETREXED'}}
    assert reconcile_drug('pemetrexed',result,'iv')['status']=='mismatch'
    assert reconcile_drug('carboplatin',result,'iv')['status']!='matched'
    consistent={'identity':{'canonical_name':'carboplatin','active_ingredients':['CARBOPLATIN'],'route':'intravenous','product':'CARBOPLATIN'}}
    assert reconcile_drug('carboplatin',consistent,'iv')['status']=='matched'


def test_single_drug_salt_and_manufacturer_title_confirms_identity():
    identity = {'canonical_name': 'pemetrexed', 'route': 'intravenous',
                'product': 'PEMETREXED (PEMETREXED DISODIUM) INJECTION, POWDER, '
                           'LYOPHILIZED, FOR SOLUTION [SAGENT PHARMACEUTICALS]'}
    assert reconcile_drug('pemetrexed', {'identity': identity}, 'iv')['status'] == 'matched'
    for product in ('PEMETREXED (PEMETREXED DISODIUM) AND CISPLATIN INJECTION '
                    '[SAGENT PHARMACEUTICALS]',
                    'PEMETREXED (PEMETREXED DISODIUM), CISPLATIN INJECTION '
                    '[SAGENT PHARMACEUTICALS]'):
        identity['product'] = product
        assert reconcile_drug('pemetrexed', {'identity': identity}, 'iv')['status'] != 'matched'


@pytest.mark.parametrize('identity', [
    {'canonical_name': 'pemetrexed', 'generic_names': ['PEMETREXED'],
     'product': 'PEMETREXED AND CISPLATIN'},
    {'canonical_name': 'pemetrexed', 'generic_names': ['PEMETREXED'],
     'product': 'NOT PEMETREXED'},
    {'canonical_name': 'pemetrexed', 'active_ingredients': ['PEMETREXED'],
     'product': 'PEMETREXED AND CISPLATIN'},
    {'canonical_name': 'pemetrexed', 'active_ingredients': ['PEMETREXED'],
     'product': 'NOT PEMETREXED'},
    {'canonical_name': 'pemetrexed', 'product': 'PEMETREXED [CISPLATIN PHARMACEUTICALS]'},
    {'canonical_name': 'pemetrexed', 'active_ingredients': ['PEMETREXED'],
     'product': 'PEMETREXED VINORELBINE INJECTION'},
    {'canonical_name': 'pemetrexed', 'generic_names': ['PEMETREXED'],
     'product': 'PEMETREXED VINORELBINE INJECTION'},
    {'canonical_name': 'osimertinib', 'active_ingredients': ['OSIMERTINIB'],
     'product': 'TAGRISSO (OSIMERTINIB) GEFITINIB TABLET, FILM COATED '
                '[ASTRAZENECA PHARMACEUTICALS LP]'},
    {'canonical_name': 'osimertinib', 'active_ingredients': ['OSIMERTINIB'],
     'product': 'TAGRISSO-GEFITINIB (OSIMERTINIB) TABLET, FILM COATED '
                '[ASTRAZENECA PHARMACEUTICALS LP]'},
])
def test_contradictory_source_identity_fields_never_match(identity):
    target = identity.get('canonical_name', 'pemetrexed')
    assert reconcile_drug(target, {'identity': identity})['status'] != 'matched'


def test_declared_salt_biosimilar_and_manufacturer_confirm_real_label_identities():
    irinotecan = {'identity': {
        'canonical_name': 'irinotecan', 'active_ingredients': ['IRINOTECAN HYDROCHLORIDE'],
        'product': 'IRINOTECAN HYDROCHLORIDE INJECTION, SOLUTION [BLUEPOINT LABORATORIES]',
        'route': 'intravenous', 'routes': ['INTRAVENOUS'],
    }}
    bevacizumab = {'identity': {
        'canonical_name': 'bevacizumab', 'active_ingredients': ['BEVACIZUMAB'],
        'product': 'VEGZELMA (BEVACIZUMAB-ADCD) INJECTION, SOLUTION [CELLTRION USA, INC.]',
        'route': 'intravenous', 'routes': ['INTRAVENOUS'],
    }}
    assert reconcile_drug('irinotecan', irinotecan, 'iv')['status'] == 'matched'
    assert reconcile_drug('bevacizumab', bevacizumab, 'iv')['status'] == 'matched'
    assert reconcile_drug('irinotecan', irinotecan, 'oral')['status'] != 'matched'
    assert reconcile_drug('bevacizumab', bevacizumab, 'oral')['status'] != 'matched'

    for source, target, product in (
            (irinotecan, 'irinotecan',
             'IRINOTECAN HYDROCHLORIDE AND CISPLATIN INJECTION [BLUEPOINT LABORATORIES]'),
            (irinotecan, 'irinotecan',
             'IRINOTECAN HYDROCHLORIDE INJECTION [CISPLATIN LABORATORIES]'),
            (bevacizumab, 'bevacizumab',
             'VEGZELMA (BEVACIZUMAB-ADCD) AND CISPLATIN INJECTION [CELLTRION USA, INC.]'),
            (bevacizumab, 'bevacizumab',
             'VEGZELMA (BEVACIZUMAB-ADCD) INJECTION [NIVOLUMAB, INC.]'),
            (bevacizumab, 'bevacizumab',
             'UNREGISTERED (BEVACIZUMAB-ADCD) INJECTION [CELLTRION USA, INC.]')):
        conflict = {'identity': {**source['identity'], 'product': product}}
        assert reconcile_drug(target, conflict, 'iv')['status'] != 'matched'


@pytest.mark.parametrize('target,product', [
    ('temozolomide', 'TEMOZOLOMIDE CAPSULE [OPKO PHARMACEUTICALS, LLC]'),
    ('capecitabine', 'CAPECITABINE (CAPECITABINE) TABLET, FILM COATED '
                    '[NORTHSTAR RXLLC]'),
    ('levothyroxine', 'LEVOTHYROXINE SODIUM TABLET '
                      '[PREFERRED PHARMACEUTICALS, INC.]'),
])
def test_unlisted_manufacturer_does_not_override_matching_active_ingredient(target, product):
    active = 'LEVOTHYROXINE SODIUM' if target == 'levothyroxine' else target.upper()
    identity = {'canonical_name': target, 'active_ingredients': [active],
                'product': product, 'route': 'oral'}
    assert reconcile_drug(target, {'identity': identity}, 'oral')['status'] == 'matched'


@pytest.mark.parametrize('manufacturer', ['某某纳武利尤单抗', '厂商nivolumab'])
def test_embedded_other_drug_in_manufacturer_never_matches(manufacturer):
    identity = {'canonical_name': 'levothyroxine', 'active_ingredients': ['LEVOTHYROXINE'],
                'product': f'LEVOTHYROXINE [{manufacturer}]', 'route': 'oral'}
    assert reconcile_drug('levothyroxine', {'identity': identity}, 'oral')['status'] != 'matched'


@pytest.mark.parametrize('manufacturer', [
    'ACME AND CO', 'ACME PLUS CO', 'ACME WITHOUT CO',
    'SALIM TANG PHARMA', 'SALIM TAI PHARMA',
])
def test_manufacturer_language_is_not_product_combination_or_negation(manufacturer):
    identity = {'canonical_name': 'levothyroxine', 'active_ingredients': ['LEVOTHYROXINE'],
                'product': f'LEVOTHYROXINE [{manufacturer}]', 'route': 'oral'}
    assert reconcile_drug('levothyroxine', {'identity': identity}, 'oral')['status'] == 'matched'


def test_route_collection_matches_any_declared_route_regardless_of_order():
    result = {'identity': {'canonical_name': 'pemetrexed', 'active_ingredients': ['PEMETREXED'],
                           'routes': ['ORAL', 'INTRAVENOUS']}}
    assert reconcile_drug('pemetrexed', result, 'iv')['status'] == 'matched'
    timed = {'identity': {'canonical_name': 'pemetrexed', 'active_ingredients': ['PEMETREXED'],
                          'route': '静脉输注（10分钟）'}}
    assert reconcile_drug('pemetrexed', timed, 'iv')['status'] == 'matched'
    assert reconcile_drug('pemetrexed', timed, 'oral')['status'] != 'matched'


def test_declared_active_ingredient_allows_brand_and_formulation_title():
    result = {'identity': {'canonical_name': 'osimertinib', 'active_ingredients': ['OSIMERTINIB'],
                           'route': 'oral',
                           'product': 'TAGRISSO (OSIMERTINIB) TABLET, FILM COATED '
                                      '[ASTRAZENECA PHARMACEUTICALS LP]'}}
    assert reconcile_drug('osimertinib', result, 'oral')['status'] == 'matched'


def test_repeated_same_brand_formulations_confirm_identity_without_opening_conflicts():
    identity = {'canonical_name': 'pembrolizumab', 'active_ingredients': ['PEMBROLIZUMAB'],
                'route': 'intravenous',
                'product': 'KEYTRUDA (PEMBROLIZUMAB) INJECTION, POWDER, LYOPHILIZED, '
                           'FOR SOLUTION KEYTRUDA (PEMBROLIZUMAB) INJECTION, SOLUTION '
                           '[MERCK SHARP & DOHME LLC]'}
    assert reconcile_drug('pembrolizumab', {'identity': identity}, 'iv')['status'] == 'matched'
    assert reconcile_drug('pembrolizumab', {'identity': identity}, 'oral')['status'] != 'matched'
    for product in (
            'KEYTRUDA (PEMBROLIZUMAB) INJECTION OPDIVO (PEMBROLIZUMAB) INJECTION',
            'CISPLATIN (PEMBROLIZUMAB) INJECTION [MERCK SHARP & DOHME LLC]',
            'GEFITINIB (PEMBROLIZUMAB) INJECTION [MERCK SHARP & DOHME LLC]',
            'UNREGISTERED (PEMBROLIZUMAB) INJECTION [MERCK SHARP & DOHME LLC]',
            'KEYTRUDA (CISPLATIN) INJECTION [MERCK SHARP & DOHME LLC]',
            'CISPLATIN INJECTION [MERCK SHARP & DOHME LLC]',
            'KEYTRUDA (PEMBROLIZUMAB) INJECTION CISPLATIN [MERCK SHARP & DOHME LLC]',
            'KEYTRUDA (PEMBROLIZUMAB) INJECTION [CISPLATIN LLC]',
            'KEYTRUDA (PEMBROLIZUMAB) INJECTION [GEFITINIB LLC]',
            'KEYTRUDA (PEMBROLIZUMAB) INJECTION [NIVOLUMAB LLC]',
            'KEYTRUDA (PEMBROLIZUMAB) INJECTION [NIVOLUMAB BIOTECH LLC]',
            'KEYTRUDA (PEMBROLIZUMAB) INJECTION [NIVOLUMAB HEALTHCARE LLC]',
            'NIVOLUMAB INJECTION [MERCK SHARP & DOHME LLC]'):
        conflicting = {**identity, 'product': product}
        assert reconcile_drug('pembrolizumab', {'identity': conflicting}, 'iv')['status'] != 'matched'
        generic_only = {**conflicting, 'active_ingredients': [], 'generic_names': ['PEMBROLIZUMAB']}
        assert reconcile_drug('pembrolizumab', {'identity': generic_only}, 'iv')['status'] != 'matched'
    conflicting = {**identity, 'active_ingredients': ['PEMBROLIZUMAB', 'CISPLATIN']}
    assert reconcile_drug('pembrolizumab', {'identity': conflicting}, 'iv')['status'] != 'matched'
    qualified = '帕博利珠单抗 (pembrolizumab)（条件性组件）'
    assert reconcile_drug(qualified, {'identity': identity}, 'iv')['status'] == 'matched'
    for qualifier in ('CISPLATIN', 'CISPLATIN INJECTION', 'CISPLATIN 100 MG',
                      'CISPLATIN100MG', '顺铂100mg', 'NIVOLUMAB100MG',
                      'IRESSA TABLETS', '吉非替尼片', 'NIVOLUMAB'):
        assert reconcile_drug(f'pembrolizumab（{qualifier}）', {'identity': identity}, 'iv')['status'] != 'matched'
    for qualifier in ('100MG', 'pembrolizumab100mg', '待器官功能确定'):
        assert reconcile_drug(f'pembrolizumab（{qualifier}）', {'identity': identity}, 'iv')['status'] == 'matched'
    for conflicting in (
            {**identity, 'canonical_name': 'cisplatin'},
            {**identity, 'generic_names': ['CISPLATIN']},
            {**identity, 'canonical_name': 'cisplatin', 'generic_names': ['CISPLATIN']}):
        assert reconcile_drug('pembrolizumab', {'identity': conflicting}, 'iv')['status'] != 'matched'


def test_source_declared_identity_does_not_require_a_local_alias():
    sg = {'identity': {'canonical_name': 'sacituzumab govitecan',
                       'active_ingredients': ['SACITUZUMAB GOVITECAN'],
                       'route': 'intravenous'}}
    assert reconcile_drug('sacituzumab govitecan', sg, 'iv')['status'] == 'matched'
    dato = {'identity': {'canonical_name': 'datopotamab deruxtecan',
                         'generic_names': ['DATOPOTAMAB DERUXTECAN'],
                         'routes': ['INTRAVENOUS']}}
    assert reconcile_drug('datopotamab deruxtecan', dato, 'intravenous')['status'] == 'matched'
    tdxd = {'identity': {'canonical_name': 'trastuzumab deruxtecan',
                         'generic_names': ['FAM-TRASTUZUMAB DERUXTECAN-NXKI'],
                         'product': 'Enhertu', 'routes': ['INTRAVENOUS']}}
    assert reconcile_drug('trastuzumab deruxtecan', tdxd, 'intravenous')['status'] == 'matched'
    query_echo = {'identity': {'canonical_name': 'datopotamab deruxtecan',
                               'route': 'intravenous'}}
    assert reconcile_drug('datopotamab deruxtecan', query_echo, 'iv')['status'] == 'needs_identity_review'
    combination = {'identity': {'canonical_name': 'sacituzumab govitecan',
                                'active_ingredients': ['SACITUZUMAB GOVITECAN', 'OTHER DRUG'],
                                'route': 'intravenous'}}
    assert reconcile_drug('sacituzumab govitecan', combination, 'iv')['status'] == 'needs_identity_review'


def test_generic_and_product_fallback_reject_combination_and_negated_titles():
    multi_generic = {'identity': {'canonical_name': 'pemetrexed',
                                  'generic_names': ['PEMETREXED', 'CISPLATIN'],
                                  'product': 'PEMETREXED'}}
    assert reconcile_drug('pemetrexed', multi_generic)['status'] != 'matched'
    for title in ('PEMETREXED/CISPLATIN', 'PEMETREXED AND CISPLATIN',
                  'PEMETREXED WITH CISPLATIN', 'PEMETREXED-CISPLATIN', 'NOT PEMETREXED? NO'):
        result = {'identity': {'canonical_name': 'pemetrexed', 'product': title}}
        assert reconcile_drug('pemetrexed', result)['status'] != 'matched'
    single_product = {'identity': {'canonical_name': 'pemetrexed', 'product': 'PEMETREXED INJECTION'}}
    assert reconcile_drug('pemetrexed', single_product)['status'] == 'matched'
    hyphenated_single = {'identity': {'canonical_name': 'amoxicillin-clavulanate',
                                      'product': 'AMOXICILLIN-CLAVULANATE TABLETS'}}
    assert reconcile_drug('amoxicillin-clavulanate', hyphenated_single)['status'] == 'matched'
    extra_ingredient = {'identity': {'canonical_name': 'amoxicillin-clavulanate',
                                     'product': 'AMOXICILLIN-CLAVULANATE-CISPLATIN'}}
    assert reconcile_drug('amoxicillin-clavulanate', extra_ingredient)['status'] != 'matched'
    strength_separator = {'identity': {'canonical_name': 'pemetrexed',
                                       'product': 'PEMETREXED FOR INJECTION - 100 MG VIAL'}}
    assert reconcile_drug('pemetrexed', strength_separator)['status'] == 'matched'
    for target, title in (('cisplatin', 'CISPLATIN-5FU'),
                          ('cisplatin', 'CISPLATIN - 5 FU'),
                          ('pemetrexed', 'PEMETREXED-5FU'),
                          ('pemetrexed', 'PEMETREXED CISPLATIN'),
                          ('cisplatin', 'CISPLATIN PEMETREXED'),
                          ('pemetrexed', 'PEMETREXED - 100 MG CISPLATIN'),
                          ('cisplatin', 'CISPLATIN 培美曲塞'),
                          ('pemetrexed', 'PEMETREXED 顺铂'),
                          ('cisplatin', 'CISPLATIN ５ＦＵ'),
                          ('cisplatin', 'CISPLATIN ＰＥＭＥＴＲＥＸＥＤ')):
        result = {'identity': {'canonical_name': target, 'product': title}}
        assert reconcile_drug(target, result)['status'] != 'matched'


def test_single_hit_root_handle_cannot_bypass_truncated_preview_boundary():
    ctx=context();row=ctx['_receipt_store'].record('search_evidence',{},json.dumps({'hits':[{'text':'A'*8000,'provenance':{}}]}))
    claim={'claim':'long source','evidence_handle':receipt_handle(row)}
    assert bind_claim_receipts([claim],[row],ctx)


def test_full_visible_2000_character_window_does_not_require_redundant_read():
    ctx=context();row=ctx['_receipt_store'].record('search_evidence',{},json.dumps({'hits':[{'text':'A'*2000,'provenance':{}}]}))
    e=envelope(row,ctx);assert e['hits'][0]['text']=='A'*2000
    assert not bind_claim_receipts([{'claim':'visible','evidence_handle':e['hits'][0]['evidence_handle']}],[row],ctx)


def test_read_handle_resolves_parent_for_continuation_and_another_section():
    ctx=context();row=label(ctx)
    with evidence_context(ctx):
        first=json.loads(fetch_evidence_receipt(receipt_handle(row)+':section:dosage_administration'))
        second=json.loads(fetch_evidence_receipt(first['evidence_handle'],offset=first['continuation_offset']))
        warning=json.loads(fetch_evidence_receipt(first['evidence_handle'],section='warnings_precautions'))
    assert second['text']=='A'*12000 and second['offset']==12000
    assert 'copy next_read.tool_name and next_read.args exactly' in first['read_instruction']
    assert warning['text']=='WARN' and warning['parent_receipt_id']==row['receipt_id']


def test_exact_actual_call_args_do_not_replace_an_explicit_execution_handle():
    import inspect
    from skills.clinical_evidence_retrieval import fetch_evidence_passage
    ctx=context();args=inspect.signature(fetch_evidence_passage).bind('synthetic',1,10);args.apply_defaults()
    row=ctx['_receipt_store'].record('fetch_evidence_passage',dict(args.arguments),json.dumps({'hits':[{'text':'actual visible text','provenance':{}}]}))
    c={'claim':'legacy exact args','tool_name':'fetch_evidence_passage','tool_args':{'corpus_id':'synthetic','start_line':1,'end_line':10}}
    findings = bind_claim_receipts([c],[row],ctx)
    assert [finding['reason'] for finding in findings] == ['missing_execution_handle']
    assert 'evidence_receipt_id' not in c


def test_label_section_window_binds_and_full_reads_still_aggregate():
    """An exact window is citable; reading the remainder upgrades its snapshot."""
    ctx = context()
    long_row = ctx['_receipt_store'].record('pharmacy_label_lookup', {'drug_name': 'bevacizumab'}, json.dumps({
        'status': 'success', 'result_version': '2.0.0', 'retrieval_status': 'content_available',
        'identity': {'canonical_name': 'bevacizumab', 'route': 'intravenous', 'jurisdiction': 'US'},
        'safety_sections': {'warnings_precautions': 'W' * 14000},
        'source_provenance': {'document_id': 'test-label', 'source_sha256': 'b' * 64}}))
    with evidence_context(ctx):
        first = json.loads(fetch_evidence_receipt(
            receipt_handle(long_row) + ':section:warnings_precautions', max_chars=6000))
        assert first['read_required'] and first['continuation_offset'] == 6000
        claim = {'claim': 'partial section read', 'evidence_handle': first['evidence_handle']}
        findings = bind_claim_receipts([claim], ctx['_receipt_store'].rows(), ctx)
        assert not findings
        assert claim['source_core_summary'] == 'W' * 6000
        assert 'source_snapshot_scope' not in claim
        # Continue reading until the section end; mixed explicit/default page
        # sizes still contribute to the same contiguous coverage chain.
        offset = first['continuation_offset']
        while offset is not None:
            read = json.loads(fetch_evidence_receipt(first['evidence_handle'], offset=offset))
            offset = read['continuation_offset']
        claim2 = {'claim': 'full section read', 'evidence_handle': first['evidence_handle']}
        assert not bind_claim_receipts([claim2], ctx['_receipt_store'].rows(), ctx)
        # A fully-covered section citation carries the joined snapshot of every
        # read window (the claim may rely on tail-of-section details), not just
        # the single cited window.
        assert claim2['source_core_summary'] == 'W' * 14000


def test_oversize_label_section_keeps_windowed_citation_without_paging_requirement():
    """Sections above 24000 chars keep a single-window audit snapshot."""
    ctx = context()
    row = ctx['_receipt_store'].record('pharmacy_label_lookup', {'drug_name': 'x'}, json.dumps({
        'status': 'success', 'result_version': '2.0.0', 'retrieval_status': 'content_available',
        'identity': {'canonical_name': 'x', 'route': 'intravenous', 'jurisdiction': 'US'},
        'safety_sections': {'warnings_precautions': 'W' * 30000},
        'source_provenance': {'document_id': 'test-label', 'source_sha256': 'c' * 64}}))
    with evidence_context(ctx):
        first = json.loads(fetch_evidence_receipt(
            receipt_handle(row) + ':section:warnings_precautions', max_chars=6000))
        claim = {'claim': 'windowed citation of huge section', 'evidence_handle': first['evidence_handle']}
        assert not bind_claim_receipts([claim], ctx['_receipt_store'].rows(), ctx)


def test_short_label_section_single_read_still_binds():
    """The WARN-sized section in label() is fully covered by one read; the new
    gate must not regress the existing single-window binding path."""
    ctx = context(); row = label(ctx)
    with evidence_context(ctx):
        read = json.loads(fetch_evidence_receipt(
            receipt_handle(row) + ':section:warnings_precautions'))
        assert read['continuation_offset'] is None and not read['read_required']
        claim = {'claim': 'short section fully read', 'evidence_handle': read['evidence_handle']}
        assert not bind_claim_receipts([claim], ctx['_receipt_store'].rows(), ctx)


def test_tail_window_binds_without_fabricating_full_section_coverage():
    """A tail read supports only its own text, not an aggregate section snapshot."""
    ctx = context()
    row = ctx['_receipt_store'].record('pharmacy_label_lookup', {'drug_name': 'y'}, json.dumps({
        'status': 'success', 'result_version': '2.0.0', 'retrieval_status': 'content_available',
        'identity': {'canonical_name': 'y', 'route': 'intravenous', 'jurisdiction': 'US'},
        'safety_sections': {'warnings_precautions': 'W' * 14000},
        'source_provenance': {'document_id': 'test-label', 'source_sha256': 'd' * 64}}))
    with evidence_context(ctx):
        first = json.loads(fetch_evidence_receipt(
            receipt_handle(row) + ':section:warnings_precautions', offset=0, max_chars=6000))
        # Skip the middle: read only the tail window.
        tail = json.loads(fetch_evidence_receipt(
            receipt_handle(row) + ':section:warnings_precautions', offset=8000, max_chars=6000))
        assert tail['continuation_offset'] is None
        claim = {'claim': 'tail-only read', 'evidence_handle': tail['evidence_handle']}
        findings = bind_claim_receipts([claim], ctx['_receipt_store'].rows(), ctx)
        assert not findings
        assert claim['source_core_summary'] == 'W' * 6000
        assert 'source_snapshot_scope' not in claim


def test_duplicate_repair_reads_do_not_defeat_section_aggregation():
    """Repeated offset-0 reads must not defeat full-section aggregation.

    Coverage is a set of intervals, not a receipt sequence, so duplicate
    windows are joined only once when the run has read the whole section.
    """
    section = 'HEAD-DETAIL-1' * 800 + 'MID' + 'TAIL-DETAIL-2' * 800
    ctx = context()
    row = ctx['_receipt_store'].record('pharmacy_label_lookup', {'drug_name': 'r'}, json.dumps({
        'status': 'success', 'result_version': '2.0.0', 'retrieval_status': 'content_available',
        'identity': {'canonical_name': 'r', 'route': 'intravenous', 'jurisdiction': 'US'},
        'safety_sections': {'warnings_precautions': section},
        'source_provenance': {'document_id': 'test-label', 'source_sha256': 'g' * 64}}))
    with evidence_context(ctx):
        first = json.loads(fetch_evidence_receipt(
            receipt_handle(row) + ':section:warnings_precautions', max_chars=6000))
        claim = {'claim': 'window binds before aggregation', 'evidence_handle': first['evidence_handle']}
        assert not bind_claim_receipts([claim], ctx['_receipt_store'].rows(), ctx)
        assert claim['source_core_summary'] == section[:6000]
        # Re-read the same handle from offset 0, then continue
        # to the section end (duplicating the offset-0 window).
        re_read = json.loads(fetch_evidence_receipt(
            receipt_handle(row) + ':section:warnings_precautions', max_chars=6000))
        offset = re_read['continuation_offset']
        while offset is not None:
            read = json.loads(fetch_evidence_receipt(re_read['evidence_handle'], offset=offset))
            offset = read['continuation_offset']
        assert not bind_claim_receipts([claim], ctx['_receipt_store'].rows(), ctx)
        assert claim['source_core_summary'] == section
        assert 'TAIL-DETAIL-2' in claim['source_core_summary']


def test_full_section_snapshot_carries_details_outside_the_cited_window():
    """Case21 SCR regression: a fully-read section's claim snapshot must carry
    the joined text of every read window, not only the cited first window.

    The per-claim auditor judges semantic support against source_core_summary;
    when the claim relies on tail-of-section details (dose-reduction triggers)
    that live outside the single cited window, a single-window snapshot made
    the claim look partially supported even though the run read the section
    end-to-end (18 partial-support findings in mdt_session_837c59a7).
    """
    section = 'HEAD-DETAIL-1' * 800 + 'MID' + 'TAIL-DETAIL-2' * 800  # 20803 chars < 24000
    ctx = context()
    row = ctx['_receipt_store'].record('pharmacy_label_lookup', {'drug_name': 'z'}, json.dumps({
        'status': 'success', 'result_version': '2.0.0', 'retrieval_status': 'content_available',
        'identity': {'canonical_name': 'z', 'route': 'intravenous', 'jurisdiction': 'US'},
        'safety_sections': {'warnings_precautions': section},
        'source_provenance': {'document_id': 'test-label', 'source_sha256': 'e' * 64}}))
    with evidence_context(ctx):
        first = json.loads(fetch_evidence_receipt(
            receipt_handle(row) + ':section:warnings_precautions', max_chars=6000))
        offset = first['continuation_offset']
        while offset is not None:
            read = json.loads(fetch_evidence_receipt(first['evidence_handle'], offset=offset))
            offset = read['continuation_offset']
        claim = {'claim': 'reduction trigger TAIL-DETAIL-2 conditions', 'evidence_handle': first['evidence_handle']}
        assert not bind_claim_receipts([claim], ctx['_receipt_store'].rows(), ctx)
        assert claim['source_core_summary'] == section
        # The citation identity stays the first read receipt: the aggregate is
        # an audit snapshot, not a new physical source.
        assert claim['evidence_handle'] == first['evidence_handle']
        assert claim['evidence_receipt_id'] == first['evidence_receipt_id']


def test_aggregation_never_manufactures_partial_or_oversize_snapshots():
    """A gap in coverage, an oversize section, or a non-section source must
    each keep the single-window snapshot — the aggregate is derived only from
    a genuine complete read chain of one bounded section."""
    from skills.evidence_reliability.scripts.section_snapshot import aggregated_section_text
    from skills.evidence_reliability.scripts.handoff import resolve_handle, body_of
    ctx = context()
    section = 'A' * 12000
    row = ctx['_receipt_store'].record('pharmacy_label_lookup', {'drug_name': 'w'}, json.dumps({
        'status': 'success', 'result_version': '2.0.0', 'retrieval_status': 'content_available',
        'identity': {'canonical_name': 'w', 'route': 'intravenous', 'jurisdiction': 'US'},
        'safety_sections': {'warnings_precautions': section},
        'source_provenance': {'document_id': 'test-label', 'source_sha256': 'f' * 64}}))
    with evidence_context(ctx):
        first = json.loads(fetch_evidence_receipt(
            receipt_handle(row) + ':section:warnings_precautions', max_chars=6000))
        rows = ctx['_receipt_store'].rows()
        read_row, _ = resolve_handle(rows, first['evidence_handle'], ctx)
        parent_row, _ = resolve_handle(rows, body_of(read_row)['parent_receipt_id'], ctx)
        # Incomplete read chain (only window one) -> no aggregate.
        assert aggregated_section_text(rows, read_row, parent_row, 'section:warnings_precautions') is None
        # Complete chain -> aggregate equals the section.
        offset = first['continuation_offset']
        while offset is not None:
            read = json.loads(fetch_evidence_receipt(first['evidence_handle'], offset=offset))
            offset = read['continuation_offset']
        rows = ctx['_receipt_store'].rows()  # re-fetch: rows() returns deep copies
        read_row, _ = resolve_handle(rows, first['evidence_handle'], ctx)
        parent_row, _ = resolve_handle(rows, body_of(read_row)['parent_receipt_id'], ctx)
        assert aggregated_section_text(rows, read_row, parent_row, 'section:warnings_precautions') == section
        # A non-section selector never aggregates.
        assert aggregated_section_text(rows, read_row, parent_row, '') is None


def test_public_default_page_size_and_next_read_contract_are_both_12000():
    ctx = context()
    row = ctx['_receipt_store'].record('search_evidence', {}, json.dumps({
        'hits': [{'text': 'A' * 20000, 'provenance': {'document_id': 'long-passage'}}],
    }))
    with evidence_context(ctx):
        first = json.loads(fetch_evidence_receipt(receipt_handle(row) + ':hit:1'))
    assert len(first['text']) == 12000
    assert first['continuation_offset'] == 12000
    assert first['next_read']['args']['max_chars'] == 12000


def test_agent_receipt_reader_caches_exact_windows_and_rejects_overlap_variants():
    from core.evidence_receipts import scoped_receipt_reader
    ctx = context(); row = label(ctx)
    handle = receipt_handle(row) + ':section:dosage_administration'
    with evidence_context(ctx):
        first = json.loads(scoped_receipt_reader(handle, max_chars=1600))
        cached = json.loads(scoped_receipt_reader(handle, offset=0, max_chars=1600))
        assert cached == first
        assert len([r for r in ctx['_receipt_store'].rows()
                    if r['tool_name'] == 'fetch_evidence_receipt']) == 1
        for size in (3000, 4500, 5000, 6000, 12000):
            rejected = json.loads(scoped_receipt_reader(handle, offset=0, max_chars=size))
            assert rejected['reason'] == 'non_contiguous_receipt_read'
            assert rejected['next_read']['args']['offset'] == 1600
        second = json.loads(scoped_receipt_reader(
            first['continuation_handle'], offset=first['continuation_offset'], max_chars=3000))
        assert second['offset'] == 1600 and len(second['text']) == 3000
        cached_second = json.loads(scoped_receipt_reader(
            first['evidence_handle'], offset=1600, max_chars=3000))
        assert cached_second == second
        skipped = json.loads(scoped_receipt_reader(handle, offset=6000, max_chars=12000))
        assert skipped['reason'] == 'non_contiguous_receipt_read'
        assert skipped['next_read']['args']['offset'] == 4600
        third = json.loads(scoped_receipt_reader(
            second['continuation_handle'], **{
                'offset': second['continuation_offset'], 'max_chars': 12000}))
        assert third['offset'] == 4600
    reads = [r for r in ctx['_receipt_store'].rows() if r['tool_name'] == 'fetch_evidence_receipt']
    assert len(reads) == 3


def test_agent_receipt_reader_recovers_exact_historical_nonzero_window_only():
    from core.evidence_receipts import scoped_receipt_reader
    ctx = context(); row = label(ctx)
    handle = receipt_handle(row) + ':section:dosage_administration'
    with evidence_context(ctx):
        historical = json.loads(fetch_evidence_receipt(handle, offset=12000, max_chars=12000))
        before = len(ctx['_receipt_store'].rows())
        recovered = json.loads(scoped_receipt_reader(handle, offset=12000))
        assert recovered == historical
        assert len(ctx['_receipt_store'].rows()) == before
        arbitrary = json.loads(scoped_receipt_reader(handle, offset=23000, max_chars=6000))
        assert arbitrary['reason'] == 'non_contiguous_receipt_read'
        assert arbitrary['next_read']['args']['offset'] == 0
        head = json.loads(scoped_receipt_reader(handle, offset=0, max_chars=12000))
        assert head['status'] == 'success'
        continued = json.loads(scoped_receipt_reader(
            historical['continuation_handle'], offset=24000, max_chars=6000))
        assert continued['status'] == 'success'


def test_agent_receipt_reader_default_and_explicit_page_size_share_cache():
    from core.evidence_receipts import scoped_receipt_reader
    ctx = context(); row = label(ctx)
    handle = receipt_handle(row) + ':section:warnings_precautions'
    with evidence_context(ctx):
        default = scoped_receipt_reader(handle)
        explicit = scoped_receipt_reader(handle, offset=0, max_chars=12000, section='')
        assert explicit == default
        repeat = json.loads(scoped_receipt_reader(handle, offset=0, max_chars=6000))
        assert repeat['reason'] == 'non_contiguous_receipt_read'
        assert repeat['source_already_fully_read'] is True
        assert repeat['next_read'] is None
    assert len([r for r in ctx['_receipt_store'].rows()
                if r['tool_name'] == 'fetch_evidence_receipt']) == 1


def test_agent_receipt_reader_leaves_invalid_and_foreign_handles_fail_closed():
    from core.evidence_receipts import scoped_receipt_reader
    ctx = context(); row = label(ctx)
    with evidence_context(ctx):
        invalid = json.loads(scoped_receipt_reader('E-forged', offset=0))
        assert invalid['reason'] == 'unknown_or_invalid_run_receipt'
    other = context('other')
    with evidence_context(other):
        foreign = json.loads(scoped_receipt_reader(receipt_handle(row), offset=0))
        assert foreign['reason'] == 'unknown_or_invalid_run_receipt'


def test_agent_receipt_cache_survives_context_copies_and_store_rehydration():
    from core.evidence_receipts import scoped_receipt_reader
    ctx = context(); row = label(ctx)
    handle = receipt_handle(row) + ':section:dosage_administration'
    with evidence_context(ctx):
        first = json.loads(scoped_receipt_reader(handle, max_chars=1600))
    # Each bound tool invocation receives a shallow context copy. The cache must
    # remain attached to the execution-owned store rather than that copy.
    with evidence_context(dict(ctx)):
        cached = json.loads(scoped_receipt_reader(handle, max_chars=1600))
        assert cached == first
        assert getattr(ctx['_receipt_store'], '_agent_read_cache').hydrated
    resumed = dict(ctx)
    resumed['_receipt_store'] = ReceiptStore(
        resumed, 'test/pharmacy', ctx['_receipt_store'].rows())
    with evidence_context(resumed):
        recovered = json.loads(scoped_receipt_reader(handle, max_chars=1600))
        assert recovered == first
        second = json.loads(scoped_receipt_reader(
            first['continuation_handle'], offset=1600, max_chars=3000))
        assert second['status'] == 'success' and second['offset'] == 1600
    assert len([r for r in ctx['_receipt_store'].rows()
                if r['tool_name'] == 'fetch_evidence_receipt']) == 1
    assert len([r for r in resumed['_receipt_store'].rows()
                if r['tool_name'] == 'fetch_evidence_receipt']) == 2


def test_cross_stage_exact_window_creates_current_owner_receipt_then_caches_it():
    from core.evidence_receipts import scoped_receipt_reader
    stage1 = context('stage1'); row = label(stage1)
    handle = receipt_handle(row) + ':section:dosage_administration'
    with evidence_context(stage1):
        upstream = json.loads(fetch_evidence_receipt(handle, offset=12000, max_chars=12000))
    stage2_ctx = validate_context({
        'pharmacy_review_v1': True, 'evidence_handoff_version': '1.0.0',
        'receipt_run_id': 'test'})
    stage2_ctx['_receipt_store'] = ReceiptStore(
        stage2_ctx, 'test/stage2', stage1['_receipt_store'].rows())
    with evidence_context(stage2_ctx):
        downstream = json.loads(scoped_receipt_reader(handle, offset=12000, max_chars=12000))
        assert downstream['text'] == upstream['text']
        assert downstream['evidence_handle'] != upstream['evidence_handle']
        owned = [r for r in stage2_ctx['_receipt_store'].new_rows()
                 if r['tool_name'] == 'fetch_evidence_receipt']
        assert len(owned) == 1 and owned[0]['scope_id'] == 'test/stage2'
        cached = json.loads(scoped_receipt_reader(handle, offset=12000))
        assert cached == downstream
        assert len([r for r in stage2_ctx['_receipt_store'].new_rows()
                    if r['tool_name'] == 'fetch_evidence_receipt']) == 1
        claim = {'claim': 'downstream exact source', 'evidence_handle': downstream['evidence_handle']}
        assert bind_claim_receipts(
            [claim], stage2_ctx['_receipt_store'].rows(), stage2_ctx) == []
        assert claim['source_core_summary'] == downstream['text']


def test_tail_first_agent_read_repairs_head_gap_and_binds_complete_section():
    from core.evidence_receipts import scoped_receipt_reader
    ctx = context(); section = 'H' * 12000 + 'T' * 5000
    row = ctx['_receipt_store'].record('pharmacy_label_lookup', {'drug_name': 'tail-first'}, json.dumps({
        'status': 'success', 'retrieval_status': 'content_available',
        'identity': {'canonical_name': 'tail-first'},
        'safety_sections': {'warnings_precautions': section},
        'source_provenance': {'document_id': 'tail-first', 'source_sha256': 'f' * 64}}))
    handle = receipt_handle(row) + ':section:warnings_precautions'
    with evidence_context(ctx):
        tail = json.loads(fetch_evidence_receipt(handle, offset=12000, max_chars=12000))
        assert tail['continuation_offset'] is None
        head = json.loads(scoped_receipt_reader(handle, offset=0, max_chars=12000))
        assert head['status'] == 'success'
        claim = {'claim': 'complete tail-first section', 'evidence_handle': head['evidence_handle']}
        assert bind_claim_receipts([claim], ctx['_receipt_store'].rows(), ctx) == []
        assert claim['source_core_summary'] == section


def test_middle_gap_has_bounded_read_and_cannot_be_bypassed_with_larger_window():
    from core.evidence_receipts import scoped_receipt_reader
    ctx = context(); section = 'A' * 17000
    row = ctx['_receipt_store'].record('pharmacy_label_lookup', {'drug_name': 'middle-gap'}, json.dumps({
        'status': 'success', 'retrieval_status': 'content_available',
        'identity': {'canonical_name': 'middle-gap'},
        'safety_sections': {'warnings_precautions': section}}))
    handle = receipt_handle(row) + ':section:warnings_precautions'
    with evidence_context(ctx):
        raw_tail = json.loads(fetch_evidence_receipt(handle, offset=12000, max_chars=6000))
        first = json.loads(scoped_receipt_reader(handle, offset=0, max_chars=6000))
        tail = json.loads(scoped_receipt_reader(handle, offset=12000, max_chars=6000))
        assert tail == raw_tail
        oversized = json.loads(scoped_receipt_reader(handle, offset=6000, max_chars=12000))
        assert oversized['reason'] == 'non_contiguous_receipt_read'
        assert oversized['next_read']['args'] == {
            'receipt_id': handle, 'offset': 6000, 'max_chars': 6000}
        middle = json.loads(scoped_receipt_reader(handle, offset=6000, max_chars=6000))
        assert middle['status'] == 'success'
        claim = {'claim': 'complete middle-gap section', 'evidence_handle': first['evidence_handle']}
        assert bind_claim_receipts([claim], ctx['_receipt_store'].rows(), ctx) == []
        assert claim['source_core_summary'] == section


def test_cross_stage_complete_projection_can_use_different_owned_page_sizes():
    from core.evidence_receipts import scoped_receipt_reader
    stage1 = context('stage1-small-pages')
    section = 'S' * 17000
    row = stage1['_receipt_store'].record('pharmacy_label_lookup', {'drug_name': 'paged'}, json.dumps({
        'status': 'success', 'retrieval_status': 'content_available',
        'identity': {'canonical_name': 'paged'},
        'safety_sections': {'warnings_precautions': section},
        'source_provenance': {'document_id': 'paged', 'source_sha256': 'a' * 64}}))
    handle = receipt_handle(row) + ':section:warnings_precautions'
    with evidence_context(stage1):
        for offset in (0, 6000, 12000):
            read = json.loads(fetch_evidence_receipt(handle, offset=offset, max_chars=6000))
            assert read['status'] == 'success'
    stage2_ctx = validate_context({
        'pharmacy_review_v1': True, 'evidence_handoff_version': '1.0.0',
        'receipt_run_id': 'test'})
    stage2_ctx['_receipt_store'] = ReceiptStore(
        stage2_ctx, 'test/stage2-large-pages', stage1['_receipt_store'].rows())
    with evidence_context(stage2_ctx):
        first = json.loads(scoped_receipt_reader(handle, offset=0, max_chars=12000))
        assert first['status'] == 'success'
        second = json.loads(scoped_receipt_reader(
            first['continuation_handle'], offset=first['continuation_offset'], max_chars=12000))
        assert second['status'] == 'success' and second['continuation_offset'] is None
        owned = [r for r in stage2_ctx['_receipt_store'].new_rows()
                 if r['tool_name'] == 'fetch_evidence_receipt']
        assert len(owned) == 2
        assert all(r['scope_id'] == 'test/stage2-large-pages' for r in owned)
        claim = {'claim': 'complete section with new page sizes',
                 'evidence_handle': first['evidence_handle']}
        assert bind_claim_receipts([claim], stage2_ctx['_receipt_store'].rows(), stage2_ctx) == []
        assert claim['source_core_summary'] == section
        assert claim['source_agent'] == 'stage2-large-pages'
