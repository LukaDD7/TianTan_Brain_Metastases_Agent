import json
from copy import deepcopy
from unittest.mock import MagicMock

from core.evidence_policy import evidence_context, temporal_context, validate_context
from core.evidence_receipts import ReceiptStore, bind_claim_receipts, fetch_evidence_receipt
from core.revision_tracking import prepare_tasks, evaluate_tasks, apply_audit_resolutions, source_repair_requests
from skills.evidence_reliability.scripts.handoff import envelope, receipt_handle

PH = 'oncology-pharmacy-specialist'
PO = 'primary-oncology-specialist'


def source():
    return {'claim_id':'po_e01', 'claim':'Source assertion', 'citation':'Original source',
            'evidence_level':'incorrect source grade', 'source_agent':PO,
            'tool_name':'search_evidence', 'tool_args_json':'{"query":"original"}',
            'source_core_summary':'Original passage', 'evidence_handle':'real-handle',
            'source_provenance':{'source_sha256':'original'}, 'verified':True,
            'source_output_id':'run/po/0', 'source_revision':0}


def test_ref_restore_preserves_clinical_repair_and_rejects_fabricated_provenance():
    import core.v9_orchestrator_graph as graph
    original = source(); before = deepcopy(original)
    report = {'mdt_consensus':'Conditional [REF-1]', 'claim_citations':[
        {**source(), 'claim':'收窄为有条件讨论', 'citation':'REF-1',
         'evidence_level':'corrected grade', 'tool_args_json':'{"query":"invented"}',
         'source_core_summary':'Invented text', 'source_provenance':{'source_sha256':'fake'}}]}
    output, errors, _ = graph._restore_ref_citations_and_substitute(report, [original])
    claim = output['claim_citations'][0]
    assert not errors and '[REF-' not in json.dumps(output)
    assert claim['claim']=='收窄为有条件讨论' and claim['evidence_level']=='corrected grade'
    assert claim['source_claim_id']=='po_e01' and claim['claim_id']=='po_e01'
    assert claim['report_claim_revision_id'].startswith('report_')
    assert claim['source_claim']==original['claim'] and claim['source_evidence_level']==original['evidence_level']
    for key in ('tool_args_json','source_core_summary','source_agent','source_provenance','evidence_handle'):
        assert claim[key]==original[key]
    assert original==before
    # Legacy provenance merge must not reattach the old claim under another ID.
    merged = graph._merge_report_citations(output['claim_citations'], [original])
    assert len(merged)==1 and merged[0]['claim_id']==claim['claim_id']
    assert merged[0]['evidence_level']=='corrected grade'


def test_report_revision_id_is_separate_and_schema_roundtrip_keeps_lineage():
    import core.v9_orchestrator_graph as graph
    first=graph._restore_citation_provenance(source(),{'claim':'Revised wording','evidence_level':'Revised grade'})
    second=graph._restore_citation_provenance(source(),{'claim':'Another wording','evidence_level':'Revised grade'})
    assert first['claim_id']==second['claim_id']=='po_e01'
    assert first['report_claim_revision_id']!=second['report_claim_revision_id']
    loaded=graph.CitationRef.model_validate({**first,'source_provenance':None}).model_dump()
    assert loaded['source_claim']==source()['claim']
    assert loaded['report_claim_revision_id']==first['report_claim_revision_id']


def test_ref_inside_revised_claim_is_rejected_as_multi_source_claim():
    import core.v9_orchestrator_graph as graph
    result,errors,_=graph._restore_ref_citations_and_substitute({'claim_citations':[
        {'citation':'REF-1','claim':'Conditional [REF-2]','evidence_level':'revised'}]},
        [source(),{**source(),'claim_id':'other','citation':'Other source'}])
    assert any('must not contain another REF' in error for error in errors)
    assert len(result['claim_citations'])==1
    assert result['claim_citations'][0]['claim']=='Conditional [REF-2]'


def test_ref_without_explicit_repair_keeps_source_and_conflicting_repair_is_visible():
    import core.v9_orchestrator_graph as graph
    result, errors, _ = graph._restore_ref_citations_and_substitute({'text':'[REF-1]'}, [source()])
    assert not errors
    claim = result['claim_citations'][0]
    assert claim['claim']==source()['claim'] and claim['claim_origin']=='verbatim'
    assert claim['source_output_id']=='run/po/0' and claim['source_revision']==0
    _, errors, _ = graph._restore_ref_citations_and_substitute({'claim_citations':[
        {'citation':'REF-1','claim':'a'}, {'citation':'REF-1','claim':'b'}]}, [source()])
    assert errors and 'conflicting revisions' in errors[0]


def records(revision=0, matrix=None):
    return [{'agent':PO,'output_id':f'run/po/{revision}','source_revision':revision,
             'status':'success','extraction_method':'structured_response',
             'output':{'systemic_assessment':{'systemic_options':[
        {'option_id':'triple','components':[{'drug_name':name} for name in ('a','b','c')]}]}}},
        {'agent':PH,'output_id':f'run/ph/{revision}','source_revision':revision,'status':'success',
         'extraction_method':'structured_response', 'output':{'pharmacy_assessment':{
             'option_reviews':[{'source_option_id':'triple'}], 'evidence_support_matrix':matrix or []}}}]


def task_ledger():
    return prepare_tasks({'sa_revision_requests':[{'agent':PH,'finding_id':'matrix',
        'reason':'Missing matrix','instruction':'Fill every component','target_field':'pharmacy_assessment.evidence_support_matrix'}]}, records())


def test_structured_submission_without_matrix_cannot_close_repair():
    ledger = task_ledger()
    assert evaluate_tasks(ledger,records())==ledger  # Cached output is not a repair.
    checked = evaluate_tasks(ledger,records(1))
    task = checked[PH+':matrix']
    assert task['status']=='unresolved' and task['attempts']==1 and task['mechanical_failures']
    assert evaluate_tasks(checked,records(1))==checked  # Same output does not count twice.
    attempted = apply_audit_resolutions(checked,[{'owner':PH,'finding_id':'matrix','status':'resolved','rationale':'looks fine'}])
    assert attempted[PH+':matrix']['status']=='unresolved'


def test_matrix_checks_each_combination_component_and_requires_independent_closure():
    partial = [{'option_ids':['triple'],'component_names':['a','b'],'support':'uncertain'}]
    checked = evaluate_tasks(task_ledger(), records(1,partial))
    assert checked[PH+':matrix']['status']=='unresolved'
    assert any('c' in failure for failure in checked[PH+':matrix']['mechanical_failures'])
    partial[0]['component_names'].append('c')
    checked = evaluate_tasks(task_ledger(), records(1,partial))
    assert checked[PH+':matrix']['status']=='awaiting_clinical_review'
    assert apply_audit_resolutions(checked,[])==checked
    closed = apply_audit_resolutions(checked,[{'owner':PH,'finding_id':'matrix','status':'resolved',
        'rationale':'All three component questions carry explicit uncertainty and next steps.'}])
    assert closed[PH+':matrix']['status']=='resolved'


def finding(**kwargs):
    return dict(finding_id='grade',kind='source_plan',owner='python',severity='major',location='claim_citations',
                description='Wrong source grade',repair_instruction='Reassess original source and grade',
                evidence_ids=['po_e01'],semantic_support='unsupported',patient_applicability='applicable',**kwargs)


def latest_source_outputs():
    return [dict(row, output={'oncology_citations':[source()]},
                 status='success', extraction_method='structured_response',
                 output_id=f'run/po/{row.get("source_revision", 0)}')
            for row in records()]


def test_source_semantics_wrongly_owned_by_python_return_to_source_sa():
    latest = latest_source_outputs()
    requests = source_repair_requests([finding()], [source()], latest)
    assert requests[0]['agent']==PO and requests[0]['reported_owner']=='python'
    assert requests[0]['finding_id']=='grade'
    wrongly_labelled = finding()
    wrongly_labelled.update(kind='citation_display',semantic_support='partial')
    assert source_repair_requests([wrongly_labelled],[source()],latest)[0]['agent']==PO
    cosmetic = {**wrongly_labelled,'semantic_support':'direct'}
    assert not source_repair_requests([cosmetic],[source()],latest)


def test_report_expression_and_ambiguous_evidence_never_get_guessed_source_owner():
    latest = latest_source_outputs()
    report_finding = finding(); report_finding.update(kind='report_expression',owner='orchestrator')
    assert not source_repair_requests([report_finding],[source()],latest)
    assert not source_repair_requests([finding()],[{**source(),'claim':'Chair changed assertion'}],latest)
    unknown = finding(); unknown['evidence_ids']=['nonexistent']
    assert not source_repair_requests([unknown],[source()],latest)


def test_preflight_does_not_consume_formal_source_audit_base_budget():
    import core.v9_orchestrator_graph as graph
    state={'run_contract_context':{'pharmacy_review_v1':True},'sa_revision_count':1,
           'sa_preflight_revision_count':1, 'sa_revision_requests':[{'agent':PO}]}
    assert graph.route_after_orchestrator_sa_preflight_review(state)=='node_prepare_sa_revisions'
    state.update(final_report=json.dumps({'claim_citations':[source()]}),
                 sa_outputs=latest_source_outputs(),
                 audit_result={'clinical_findings':[finding()]},gate_1_passed=False)
    assert graph.route_after_gate_1(state)=='node_prepare_quality_repair'


def test_revision_dispatch_groups_same_agent_and_carries_all_unclosed_tasks():
    import core.v9_orchestrator_graph as graph
    state={'patient_input':'synthetic','sa_outputs':records(), 'sa_revision_tasks':task_ledger(),
           'sa_revision_requests':[{'agent':PH,'instruction':'matrix'},{'agent':PH,'instruction':'another issue'}]}
    sends=graph.dispatch_sa_revisions(state)
    assert len(sends)==1 and sends[0].arg['revision_tasks'][0]['finding_id']=='matrix'
    assert 'matrix' in sends[0].arg['revision_reason'] and 'another issue' in sends[0].arg['revision_reason']
    assert sends[0].arg['prior_output']==records()[-1]['output']


def test_revision_dispatch_carries_reviewer_rationale_and_gate_rules():
    import core.v9_orchestrator_graph as graph
    from core.revision_tracking import apply_audit_resolutions
    ledger = apply_audit_resolutions(
        evaluate_tasks(task_ledger(), records(1)),
        [{'owner': PH, 'finding_id': 'matrix', 'status': 'unresolved',
          'rationale': '核心修复已到位，但 matrix 缺第 3 个组件的支持行。'}])
    state = {'patient_input': 'synthetic', 'sa_outputs': records(1),
             'sa_revision_tasks': ledger,
             'sa_revision_requests': [{'agent': PH, 'instruction': 'matrix'}],
             'gate_1_passed': False,
             'gate_1_metrics': {'egr': 0.72, 'egr_passed': False,
                                'support_consistency_rate': 0.74, 'support_passed': False,
                                'auditor_passed': True, 'has_detected_violations': False}}
    sends = graph.dispatch_sa_revisions(state)
    reason = sends[0].arg['revision_reason']
    assert 'prior_clinical_review' in reason and '核心修复已到位' in reason
    assert 'EGR=0.72 < 0.85' in reason and 'SCR=0.74 < 0.85' in reason
    from core.revision_context import revision_task_instructions
    projected = json.loads(revision_task_instructions(
        [row for row in ledger.values() if row.get('status') != 'resolved']))
    review = projected[0]['prior_clinical_review']
    assert review['status'] == 'unresolved'
    assert review['checked_output_id'] == 'run/ph/1'
    assert '核心修复已到位' in review['rationale']


def test_gate_summary_never_claims_pass_with_uninterpretable_metrics():
    import core.v9_orchestrator_graph as graph
    state = {'patient_input': 'synthetic', 'sa_outputs': records(1),
             'sa_revision_tasks': task_ledger(),
             'sa_revision_requests': [{'agent': PH, 'instruction': 'matrix'}],
             'gate_1_passed': True,
             'gate_2_passed': False,
             'gate_1_metrics': {'egr': None, 'egr_passed': None,
                                'support_consistency_rate': None, 'support_passed': None,
                                'auditor_passed': None, 'has_detected_violations': False}}
    reason = graph.dispatch_sa_revisions(state)[0].arg['revision_reason']
    assert 'metrics unavailable' in reason and 'EGR=None' not in reason
    assert 'Gate 2 (report structure) FAILED' in reason


def test_reviewed_tasks_get_one_reserved_budget_pass_generic_requests_do_not():
    import core.v9_orchestrator_graph as graph
    unresolved_reviewed = {PH + ':matrix': {
        'owner': PH, 'finding_id': 'matrix', 'status': 'unresolved',
        'clinical_review': {'status': 'unresolved', 'rationale': 'Still missing a row.'},
        'description': 'Missing matrix', 'required_action': 'Fill every component',
        'target_field': 'pharmacy_assessment.evidence_support_matrix', 'acceptance_checks': []}}
    state = {'sa_revision_requests': [{'agent': PH, 'reason': 'audit'}],
             'sa_revision_tasks': unresolved_reviewed, 'sa_revision_count': graph.SA_REVISION_BUDGET}
    assert graph._sa_revision_budget_allows(state) is True
    unreviewed = dict(unresolved_reviewed[PH + ':matrix'])
    unreviewed.pop('clinical_review')
    state['sa_revision_tasks'] = {PH + ':matrix': unreviewed}
    assert graph._sa_revision_budget_allows(state) is False
    state['sa_revision_count'] = graph.SA_REVISION_BUDGET + graph.SA_REVIEWED_REVISION_BUDGET
    state['sa_revision_tasks'] = unresolved_reviewed
    assert graph._sa_revision_budget_allows(state) is False
    # A blocked verdict is an admitted limitation, not a repairable failure.
    blocked = {PH + ':matrix': {**unresolved_reviewed[PH + ':matrix'],
                                'clinical_review': {'status': 'blocked', 'rationale': 'Impossible as requested.'}}}
    state.update(sa_revision_tasks=blocked, sa_revision_count=graph.SA_REVISION_BUDGET)
    assert graph._sa_revision_budget_allows(state) is False
    requests = graph._source_repair_requests({
        'run_contract_context': {'pharmacy_review_v1': True},
        'sa_revision_tasks': blocked,
        'sa_revision_count': graph.SA_REVISION_BUDGET,
        'audit_result': {}, 'final_report': ''})
    assert requests == []


def test_binding_repair_requires_actual_valid_claim_binding():
    old={'agent':PO,'source_revision':0,'output_id':'old','status':'success',
         'extraction_method':'structured_response','output':{'oncology_citations':[]},
         'binding_findings':[{'claim_id':'c','reason':'missing_execution_handle','recovery':'Read actual receipt'}]}
    ledger=prepare_tasks({'sa_revision_requests':[{'agent':PO,'reason':'repair'}]},[old])
    new={**old,'source_revision':1,'output_id':'new','extraction_method':'structured_response',
         'output':{'oncology_citations':[{'claim_id':'c','evidence_handle':'old-unread'}]}}
    checked=evaluate_tasks(ledger,[new])
    task=checked[PO+':binding_c']
    assert task['status']=='unresolved' and 'binding' in task['mechanical_failures'][0]


def test_legacy_whole_section_task_accepts_current_executed_window():
    context=ctx()
    store=ReceiptStore(context,'t/'+PH)
    context['_receipt_store']=store
    row=store.record('search_evidence',{},json.dumps({
        'status':'success','hits':[{'text':'A'*14000,'provenance':{}}]}))
    old={'agent':PH,'source_revision':0,'output_id':'old','status':'success',
         'extraction_method':'structured_response','output':{},
         'binding_findings':[{'claim_id':'c','source_handle':receipt_handle(row)+':hit:1',
             'reason':'read_remaining_section_before_citing_label_section',
             'recovery':'Read every window until continuation_offset is null'}]}
    legacy={'owner':PH,'finding_id':'binding_c','status':'unresolved',
            'reason':'read_remaining_section_before_citing_label_section',
            'required_action':'Read every window until continuation_offset is null',
            'description':'Legacy whole-section requirement',
            'target_field':'c','acceptance_checks':[{'kind':'bound_claims','claim_ids':['c']}],
            'baseline_output_id':'old','baseline_revision':0}
    ledger=prepare_tasks({'sa_revision_requests':[],
                          'sa_revision_tasks':{PH+':binding_c':legacy}},[old])
    with evidence_context(context):
        read=json.loads(fetch_evidence_receipt(receipt_handle(row)+':hit:1'))
        output={'pharmacy_citations':[{'claim_id':'c','claim':'visible window',
                                      'evidence_handle':read['evidence_handle']}]}
        findings=bind_claim_receipts(output['pharmacy_citations'],store.rows(),context)
    new={**old,'source_revision':1,'output_id':'new','output':output,'binding_findings':findings}
    task=evaluate_tasks(ledger,[new])[PH+':binding_c']
    assert not findings and read['truncated']
    assert task['status']=='awaiting_clinical_review'
    assert 'until continuation_offset' not in task['required_action']
    assert task['baseline_output_id'] is None


def test_withdrawing_unsupported_claim_is_a_submission_but_dangling_links_fail():
    old={'agent':PO,'source_revision':0,'output_id':'old','status':'success',
         'extraction_method':'structured_response','output':{'oncology_citations':[]},
         'binding_findings':[{'claim_id':'c','reason':'missing_execution_handle','recovery':'Read or withdraw unsupported assertion'}]}
    ledger=prepare_tasks({'sa_revision_requests':[{'agent':PO,'reason':'repair'}]},[old])
    new={**old,'source_revision':1,'output_id':'new','extraction_method':'structured_response','binding_findings':[],
         'output':{'oncology_citations':[],'limitations':'Source unavailable; no positive recommendation.'}}
    checked=evaluate_tasks(ledger,[new]);task=checked[PO+':binding_c']
    assert task['status']=='unresolved' and task['withdrawn_claim_ids']==['c']
    new['output']['local_rejected_alternatives']=[
        'c withdrawn because the prior wording was unsupported; reassess only with direct evidence']
    checked=evaluate_tasks(ledger,[new]);task=checked[PO+':binding_c']
    assert task['status']=='awaiting_clinical_review' and task['withdrawn_claim_ids']==['c']
    new['output']['systemic_assessment']={'evidence_ids':['c']}
    assert evaluate_tasks(ledger,[new])[PO+':binding_c']['status']=='unresolved'


def ctx():
    context=validate_context({'pharmacy_review_v1':True,'evidence_handoff_version':'1.0.0','receipt_run_id':'t'})
    context['_receipt_store']=ReceiptStore(context,'t/'+PO)
    return context


def test_read_status_consistent_and_nested_preview_must_be_read():
    context=ctx();store=context['_receipt_store']
    row=store.record('fetch_evidence_passage',{},json.dumps({'status':'success','truncated':False,
        'hits':[{'text':'short excerpt','truncated':True,'provenance':{}}]}))
    view=envelope(row,context);hit=view['hits'][0]
    assert view['truncated'] and view['read_required'] and hit['read_required']
    assert hit['next_read']['args']['receipt_id']==hit['evidence_handle']
    with evidence_context(context):
        assert bind_claim_receipts([{'claim':'test','evidence_handle':hit['evidence_handle']}],store.rows(),context)
        read=json.loads(fetch_evidence_receipt(**hit['next_read']['args']))
        assert read['source_is_excerpt'] and read['text']=='short excerpt'
        claim={'claim':'visible excerpt only','evidence_handle':read['evidence_handle']}
        assert not bind_claim_receipts([claim],store.rows(),context)
        assert claim['source_core_summary']=='short excerpt'


def test_transport_omitted_hit_cannot_be_cited_without_readback():
    context=ctx();store=context['_receipt_store']
    row=store.record('search_evidence',{},json.dumps({'hits':[{'text':'A'*5500} for _ in range(4)]}))
    view=envelope(row,context)
    assert view['hits_truncated'] and len(view['hits'])<4
    claim={'claim':'omitted hit','evidence_handle':receipt_handle(row)+':hit:4'}
    assert bind_claim_receipts([claim],store.rows(),context)
    with evidence_context(context):
        read=json.loads(fetch_evidence_receipt(receipt_handle(row)+':hit:4'))
        assert not bind_claim_receipts([{'claim':'read hit','evidence_handle':read['evidence_handle']}],store.rows(),context)


def test_nonpassage_tool_body_omitted_by_transport_also_requires_readback():
    context=ctx();store=context['_receipt_store']
    row=store.record('pubmed_fetch_pmids_skill',{},json.dumps({'status':'success','articles':[{'abstract':'A'*12000}]}))
    view=envelope(row,context)
    assert view['read_required'] and 'articles' not in view
    claim={'claim':'unread body','evidence_handle':receipt_handle(row)}
    assert bind_claim_receipts([claim],store.rows(),context)[0]['reason']=='read_omitted_tool_body_then_cite_read_handle'
    with evidence_context(context):
        read=json.loads(fetch_evidence_receipt(**view['next_read']['args']))
        claim={'claim':'visible window','evidence_handle':read['evidence_handle']}
        assert not bind_claim_receipts([claim],store.rows(),context)
        assert len(claim['source_core_summary'])==12000


def test_read_window_continuation_is_executable():
    context=ctx();store=context['_receipt_store']
    row=store.record('search_evidence',{},json.dumps({'hits':[{'text':'A'*14000}]}))
    with evidence_context(context):
        one=json.loads(fetch_evidence_receipt(receipt_handle(row)+':hit:1'))
        assert one['read_required'] and one['truncated']
        two=json.loads(fetch_evidence_receipt(**one['next_read']['args']))
        assert two['offset']==12000 and len(two['text'])==2000
        assert not two['read_required'] and not two['truncated']


def test_downstream_preview_read_request_recovers_same_nonzero_window():
    from core.clinical_sa_middleware import project_stage1_output_for_downstream
    context=ctx();store=context['_receipt_store']
    row=store.record('pubmed_fetch_pmids_skill',{},json.dumps({'status':'success','text':'A'*12000+'B'*5000}))
    with evidence_context(context):
        original=json.loads(fetch_evidence_receipt(receipt_handle(row),offset=12000,max_chars=12000))
        read_row=store.rows()[-1]
        claim={'claim':'window claim','evidence_handle':original['evidence_handle'],
               'tool_name':'fetch_evidence_receipt','tool_args':json.loads(read_row['tool_args_json']),
               'source_core_summary':original['text']}
        projected=project_stage1_output_for_downstream({'citations':[claim]})
        citation=projected['citations'][0]
        request=citation['source_core_summary_projection']['read_request']
        assert request['args']['offset']==12000 and request['args']['max_chars']==12000
        assert 'tool_args' not in citation and 'tool_args_json' not in citation
        recovered=json.loads(fetch_evidence_receipt(**request['args']))
        assert recovered['offset']==original['offset']
        assert recovered['text']==original['text']
        assert recovered['text_sha256']==original['text_sha256']


def test_downstream_preview_recovers_same_label_section_window():
    from core.clinical_sa_middleware import project_stage1_output_for_downstream
    context=ctx();store=context['_receipt_store']
    row=store.record('pharmacy_label_lookup',{'drug_name':'pemetrexed'},json.dumps({
        'status':'success','result_version':'2.0.0','retrieval_status':'content_available',
        'safety_sections':{'warnings_precautions':'A'*12000+'B'*5000}}))
    with evidence_context(context):
        original=json.loads(fetch_evidence_receipt(
            receipt_handle(row)+':section:warnings_precautions',offset=12000,max_chars=12000))
        read_row=store.rows()[-1]
        claim={'claim':'section window claim','evidence_handle':original['evidence_handle'],
               'tool_name':'fetch_evidence_receipt','tool_args':json.loads(read_row['tool_args_json']),
               'source_core_summary':original['text']}
        citation=project_stage1_output_for_downstream({'citations':[claim]})['citations'][0]
        request=citation['source_core_summary_projection']['read_request']
        assert request['args']['section']=='warnings_precautions'
        assert request['args']['offset']==12000
        recovered=json.loads(fetch_evidence_receipt(**request['args']))
        assert recovered['source_selector']==original['source_selector']=='section:warnings_precautions'
        assert recovered['offset']==original['offset']
        assert recovered['text']==original['text']
        assert recovered['text_sha256']==original['text_sha256']


def test_downstream_preview_recovers_tail_first_aggregated_label_section():
    from core.clinical_sa_middleware import project_stage1_output_for_downstream
    context=ctx();store=context['_receipt_store']
    text='A'*12000+'B'*5000
    row=store.record('pharmacy_label_lookup',{'drug_name':'pemetrexed'},json.dumps({
        'status':'success','result_version':'2.0.0','retrieval_status':'content_available',
        'safety_sections':{'warnings_precautions':text}}))
    with evidence_context(context):
        source_handle=receipt_handle(row)+':section:warnings_precautions'
        tail=json.loads(fetch_evidence_receipt(source_handle,offset=12000,max_chars=12000))
        claim={'claim':'complete section','evidence_handle':tail['evidence_handle']}
        findings=bind_claim_receipts([claim],store.rows(),context)
        assert not findings
        assert claim['source_core_summary']=='B'*5000
        fetch_evidence_receipt(source_handle,offset=0,max_chars=12000)
        assert not bind_claim_receipts([claim],store.rows(),context)
        assert claim['source_core_summary']==text
        assert claim['source_snapshot_scope']=={
            'kind':'complete_label_section','source_handle':receipt_handle(row),
            'selector':'section:warnings_precautions','original_chars':len(text)}
        citation=project_stage1_output_for_downstream({'citations':[claim]})['citations'][0]
        request=citation['source_core_summary_projection']['read_request']
        assert request['args']=={'receipt_id':receipt_handle(row),'offset':0,
                                 'max_chars':12000,'section':'warnings_precautions'}
        recovered=json.loads(fetch_evidence_receipt(**request['args']))
        windows=[recovered['text']]
        while recovered.get('next_read'):
            recovered=json.loads(fetch_evidence_receipt(**recovered['next_read']['args']))
            windows.append(recovered['text'])
        assert ''.join(windows)==text


def test_time_context_never_infers_clinical_date_from_record():
    text=temporal_context({'clinical_as_of':None,'knowledge_cutoff':'2026-10-19'})
    assert 'clinical_as_of=None' in text and 'do not infer' in text and '2026-10-19' in text


def test_auditor_receives_registered_safety_skill_without_filesystem_tool():
    from core.sa_configs import get_sa_config
    with evidence_context(ctx()):
        config=get_sa_config('evidence-auditor',resolve_model=False)
    assert 'Registered safety_invariants_audit_skill' in config['system_prompt']
    assert 'SI-001' in config['system_prompt'] and 'SI-015' in config['system_prompt']
    assert 'read_file' not in {tool.name for tool in config['tools']}


def test_chair_node_keeps_repair_after_full_postprocessing(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from nodes.node_orchestrator_review.tests.unit.test_node_orchestrator_review import _make_minimal_state, _mock_mdt_final_report
    context=ctx();state=_make_minimal_state();state['run_contract_context']=context
    report=_mock_mdt_final_report(claim_citations=[{'citation':'REF-1','claim':'Revised claim','evidence_level':'Revised grade'}])
    data=report.model_dump();data['mdt_consensus']='Conditional [REF-1]';report.model_dump.return_value=data
    llm=MagicMock();llm.with_structured_output.return_value.invoke.return_value={'parsed': report, 'raw': MagicMock(), 'parsing_error': None}
    monkeypatch.setattr(graph,'get_brain_client_langchain',lambda:llm)
    result=graph.node_orchestrator_review(state)
    claim=json.loads(result['final_report'])['claim_citations'][0]
    assert claim['claim']=='Revised claim' and claim['evidence_level']=='Revised grade'
    prompt=llm.with_structured_output.return_value.invoke.call_args.args[0][0].content
    assert 'AUTHORITATIVE TIME CONTEXT' in prompt
