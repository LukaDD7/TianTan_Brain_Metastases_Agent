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


def test_success_reuse_and_bounded_failure_retry_do_not_cache_events_as_evidence():
    ctx=context();calls=[]
    def transport(query: str='x'):
        """Local deterministic transport exercise."""
        calls.append(query)
        return json.dumps({'status':'success','text':'actual result'})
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


def test_query_name_cannot_override_contradictory_active_ingredient():
    result={'identity':{'canonical_name':'pemetrexed','active_ingredients':['CARBOPLATIN'],'route':'intravenous','product':'PEMETREXED'}}
    assert reconcile_drug('pemetrexed',result,'iv')['status']=='mismatch'
    assert reconcile_drug('carboplatin',result,'iv')['status']=='matched'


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
    assert second['text']=='A'*6000 and second['offset']==6000
    assert warning['text']=='WARN' and warning['parent_receipt_id']==row['receipt_id']


def test_unique_actual_call_args_recover_binding_but_missing_args_do_not_guess():
    import inspect
    from nodes.node_citation_verify.scripts.verify_citations import CITATION_TOOL_REGISTRY
    ctx=context();fn=CITATION_TOOL_REGISTRY['fetch_evidence_passage'];args=inspect.signature(fn).bind('synthetic',1,10);args.apply_defaults()
    row=ctx['_receipt_store'].record('fetch_evidence_passage',dict(args.arguments),json.dumps({'hits':[{'text':'actual visible text','provenance':{}}]}))
    c={'claim':'legacy exact args','tool_name':'fetch_evidence_passage','tool_args':{'corpus_id':'synthetic','start_line':1,'end_line':10}}
    assert not bind_claim_receipts([c],[row],ctx) and c['evidence_receipt_id']==row['receipt_id']
    assert bind_claim_receipts([{'claim':'not enough','tool_name':'fetch_evidence_passage'}],[row],ctx)


def test_label_section_claim_requires_reading_the_whole_cited_section():
    """Fix 2: a mid-section stop (read_required=True, continuation unread) cannot
    license a claim citing the section — VEGZELMA warnings §5.5-§5.9 pattern."""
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
        assert findings[0]['reason'] == 'read_remaining_section_before_citing_label_section'
        assert 'continuation_offset' in findings[0]['recovery']
        # Continue reading until the section end; binding now succeeds.
        second = json.loads(fetch_evidence_receipt(
            first['evidence_handle'], offset=first['continuation_offset']))
        third = json.loads(fetch_evidence_receipt(
            first['evidence_handle'], offset=second['continuation_offset']))
        assert third['continuation_offset'] is None
        claim2 = {'claim': 'full section read', 'evidence_handle': first['evidence_handle']}
        assert not bind_claim_receipts([claim2], ctx['_receipt_store'].rows(), ctx)
        # A fully-covered section citation carries the joined snapshot of every
        # read window (the claim may rely on tail-of-section details), not just
        # the single cited window.
        assert claim2['source_core_summary'] == 'W' * 14000


def test_oversize_label_section_keeps_windowed_citation_without_paging_requirement():
    """Sections above 24000 chars stay citable from one window — the gate never
    demands unbounded continuation reads."""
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


def test_tail_window_only_read_does_not_satisfy_section_coverage():
    """Audit finding 2: coverage must be contiguous from the section start —
    a lone read at a high offset must not bind even though it reaches the end."""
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
        claim = {'claim': 'tail-only read', 'evidence_handle': first['evidence_handle']}
        findings = bind_claim_receipts([claim], ctx['_receipt_store'].rows(), ctx)
        assert findings[0]['reason'] == 'read_remaining_section_before_citing_label_section'


def test_duplicate_repair_reads_do_not_defeat_section_aggregation():
    """MAJOR-1 audit finding: the binding recovery instruction re-reads the
    SAME source handle from offset 0, which records duplicate receipt rows at
    the same offset. Coverage is a set of intervals, not a receipt sequence —
    the aggregation must deduplicate by offset or the remediation path itself
    silently falls back to the single-window snapshot (the Case21 pathology
    resurfacing on its own repair route)."""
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
        claim = {'claim': 'partial read bounces first', 'evidence_handle': first['evidence_handle']}
        assert bind_claim_receipts([claim], ctx['_receipt_store'].rows(), ctx)[0][
            'reason'] == 'read_remaining_section_before_citing_label_section'
        # Recovery path: re-read the same handle from offset 0, then continue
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
