"""Bind clinical claims to actual executed sources; never judge clinical support."""
import hashlib
import json
from .handoff import (
    resolve_handle, selected_source, disambiguate_hit_selector,
    body_of, LABEL_TOOLS, receipt_handle,
)
from .section_snapshot import aggregated_section_text

# A joined section snapshot is only an audit projection of text already read.
# Claims may always cite their exact executed window; full-section aggregation
# stays bounded so citation assembly never requires unbounded continuation reads.
_SECTION_READ_COMPLETE_LIMIT = 24000


def is_patient_record_claim(claim):
    from core.specialist_output_hydration import has_external_source_marker
    if ((claim.get('evidence_handle') or claim.get('evidence_receipt_id'))
            or claim.get('tool_name') not in {None, '', 'patient_record'}
            or has_external_source_marker(claim)):
        return False
    explicitly_patient_owned = (
        claim.get('citation_type') == 'patient_record'
        or claim.get('verification_method') == 'patient_record'
    )
    return explicitly_patient_owned or claim.get('evidence_level') == 'N/A'


def bind_one(claim, rows, context):
    store = context.get('_receipt_store'); owner = store.scope_id.rsplit('/', 1)[-1] if store else claim.get('source_agent', 'unknown')
    if not claim.get('claim_id'):
        claim['claim_id'] = 'cl_' + hashlib.sha256(json.dumps([owner,claim.get('claim'),claim.get('citation')],ensure_ascii=False).encode()).hexdigest()[:16]
    # Patient observations do not require an external receipt. Never classify an external handle as a fact.
    if is_patient_record_claim(claim):
        return None
    claim['verified'] = False
    value = claim.get('evidence_handle') or claim.get('evidence_receipt_id')
    if not value:
        return _error(claim, owner, 'missing_execution_handle')
    try:
        row, selector = resolve_handle(rows, value, context)
        inferred_selector = disambiguate_hit_selector(
            row, selector, claim.get('source_core_summary'))
        if inferred_selector != selector:
            selector = inferred_selector
            value = f'{value}:{selector}'
        if store and row['scope_id'] != store.scope_id and owner != 'evidence-auditor':
            raise ValueError('claim_handle_owned_by_another_specialist')
        if row['tool_name'] in LABEL_TOOLS:
            from .handoff import successful
            if not successful(row) and not body_of(row).get('safety_sections'):
                raise ValueError('retrieval_failure_is_not_clinical_evidence')
            raise ValueError('read_label_section_then_cite_returned_evidence_handle')
        if row['tool_name'] == 'normalize_drug_name_skill':
            raise ValueError('normalization_metadata_is_not_clinical_evidence')
        source = selected_source(row, selector)
        if source.get('kind') == 'tool_result' and row['tool_name'] != 'fetch_evidence_receipt':
            from .handoff import envelope
            if envelope(row, context).get('read_required'):
                raise ValueError('read_omitted_tool_body_then_cite_read_handle')
        # Truncated transport previews cannot license an unread full passage.
        if source.get('kind') == 'passage':
            from .handoff import envelope, receipt_handle
            visible = envelope(row, context).get('hits', [])
            selected = selector or 'hit:1'
            hit = next((h for h in visible if h.get('evidence_handle') == receipt_handle(row)+':'+selected), None)
            if hit is None or hit.get('read_required') or len(source['text']) > 6000:
                raise ValueError('read_truncated_passage_then_cite_read_handle')
        if row['tool_name'] == 'fetch_evidence_receipt':
            parent = body_of(row).get('parent_receipt_id')
            parent_row, _ = resolve_handle(rows, parent or '', context)
            from .handoff import read_parent_error
            reason = read_parent_error(parent_row, row)
            if reason:
                raise ValueError(reason)
        snapshot_text, snapshot_scope = _claim_snapshot(rows, row, source, context)
        claim.update(evidence_receipt_id=row['receipt_id'],evidence_handle=value,
                     tool_name=row['tool_name'],tool_args=json.loads(row['tool_args_json']),
                     tool_args_json=row['tool_args_json'],source_agent=row['scope_id'].rsplit('/',1)[-1],
                     source_core_summary=snapshot_text,
                     source_provenance=source.get('provenance'),
                     physical_replay_status='not_checked')
        claim.pop('source_snapshot_scope', None)
        if snapshot_scope is not None:
            claim['source_snapshot_scope'] = snapshot_scope
        source_contract = _source_contract(row, rows, context)
        if claim.get('citation_type') is None and source_contract:
            claim['citation_type'] = source_contract[0]
        if claim.get('verification_method') is None and source_contract:
            claim['verification_method'] = source_contract[1]
        return None
    except (ValueError, TypeError, KeyError) as exc:
        return _error(claim, owner, str(exc))


def _source_contract(row, rows, context):
    tool = row['tool_name']
    if tool == 'fetch_evidence_receipt':
        try:
            parent, _ = resolve_handle(rows, body_of(row).get('parent_receipt_id') or '', context)
            tool = parent['tool_name']
        except (ValueError, TypeError, KeyError):
            return None
    if tool in LABEL_TOOLS:
        return 'drug_label', 'drug_label_api'
    return {
        'oncokb_query_skill': ('oncokb', 'oncokb_api'),
        'pubmed_search_skill': ('pubmed', 'pubmed_abstract_match'),
        'pubmed_fetch_pmids_skill': ('pubmed', 'pubmed_abstract_match'),
        'clinical_trials_search_skill': ('clinical_trials_gov', 'clinicaltrials_api'),
        'search_evidence': ('local_guideline', 'local_grep'),
        'fetch_evidence_passage': ('local_guideline', 'local_grep'),
        'read_evidence_page': ('local_guideline', 'local_grep'),
        'view_evidence_page': ('vlm_visual', 'vlm_dual_track'),
        'cns_drug_db_skill': ('cns_drug_db', 'cns_drug_db'),
    }.get(tool)


def _claim_snapshot(rows, read_row, source, context):
    """Return claim text and an explicit replay scope for aggregated sections."""
    if read_row['tool_name'] == 'fetch_evidence_receipt':
        parent = body_of(read_row).get('parent_receipt_id')
        if parent:
            try:
                parent_row, _ = resolve_handle(rows, parent, context)
            except ValueError:
                return source['text'], None
            selector = body_of(read_row).get('source_selector', '')
            aggregate = aggregated_section_text(rows, read_row, parent_row, selector)
            if aggregate is not None:
                return aggregate, {
                    'kind': 'complete_label_section',
                    'source_handle': receipt_handle(parent_row),
                    'selector': selector,
                    'original_chars': len(aggregate),
                }
    return source['text'], None


def _error(claim, owner, reason):
    claim['physical_replay_status'] = 'failed'
    claim['verification_warning'] = reason
    recovery = ('Fix: call list_run_receipts to find the exact executed search/label receipt; then call '
                'fetch_evidence_receipt with that receipt_id (and the hit/section selector) to READ the '
                'source text; then set the claim\'s evidence_handle to the read receipt\'s returned '
                'evidence_handle. A search hit handle (…:hit:N) is not a read handle. If no supporting '
                'source exists, remove or qualify the claim and disclose that.')
    if reason == 'retrieval_failure_is_not_clinical_evidence':
        recovery = ('This failed retrieval has no readable evidence body: remove this CitedClaim and '
                    'every evidence_ids link to it. Record the actual failure in '
                    'pharmacy_assessment.evidence_obligations (attempted_failed/blocked_by_policy/'
                    'partial_content), findings and limitations. Do not retry a section read that '
                    'cannot succeed or assert a clinical dose/safety rule from this receipt.')
    if reason == 'normalization_metadata_is_not_clinical_evidence':
        recovery = ('Drug-name normalization is operational metadata, not clinical evidence. Do not read '
                    'or query this receipt again. In stable pharmacy revision, use withdraw_claim_ids for '
                    'this exact claim ID, remove every evidence_ids/rule_evidence_ids reference through '
                    'the task-authorized fields, and provide withdrawal_disclosure with the claim ID, '
                    'unsupported wording, remaining limitation and next step. Keep canonical names in '
                    'medication_reconciliation; do not claim a mechanism, dose or safety rule from this '
                    'normalizer. Revise task-authorized clinical prose that repeats those unsupported '
                    'assertions; deleting citation IDs alone is not a clinical withdrawal. Record the '
                    'actual missing label or clinical source in findings/limitations.')
    return {'claim_id':claim['claim_id'],'owner':owner,'reason':reason,
            'source_handle':claim.get('evidence_handle') or claim.get('evidence_receipt_id'),
            'recovery':recovery}
