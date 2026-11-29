"""Bounded, execution-owned evidence transport. Contains no clinical inference."""
from copy import deepcopy
import hashlib
import json
import unicodedata

VERSION = '1.0.0'
LABEL_TOOLS = {'pharmacy_label_lookup', 'drug_label_lookup_skill'}
FAILED = {'error', 'no_hits', 'blocked_by_policy', 'duplicate_call_suppressed', 'metadata_only', 'partial'}


def bounded_attempts(attempts, limit=24):
    rows = []
    for attempt in (attempts if isinstance(attempts, list) else [])[:limit]:
        if not isinstance(attempt, dict):
            continue
        row = {}
        for key in ('source', 'query', 'setid', 'request_ok', 'metadata_found',
                    'content_available', 'error', 'rejected'):
            value = attempt.get(key)
            if isinstance(value, str):
                value = value[:500]
            if value is not None:
                row[key] = value
        rows.append(row)
    omitted = max(0, len(attempts) - len(rows)) if isinstance(attempts, list) else 0
    return rows, omitted


def enabled(context: dict) -> bool:
    return context.get('evidence_handoff_version') == VERSION


def receipt_handle(row: dict) -> str:
    return 'E' + hashlib.sha256(row['receipt_id'].encode()).hexdigest()[:16]


def resolve_handle(rows: list, value: str, context: dict) -> tuple:
    from core.evidence_receipts import validate_receipt
    base, _, selector = value.partition(':')
    matches = {r['receipt_id']: r for r in rows
               if (r.get('receipt_id') == base or receipt_handle(r) == base)
               and validate_receipt(r, context)}
    if len(matches) != 1:
        raise ValueError('unknown_or_ambiguous_run_handle')
    return next(iter(matches.values())), selector


def body_of(row):
    try:
        body = json.loads(row['result_json'])
    except (ValueError, TypeError):
        body = {'raw_text': row['result_json']}
    return body if isinstance(body, dict) else {'raw_text': str(body)}


def successful(row):
    body = body_of(row)
    if row['tool_name'] in {'list_evidence_corpora','normalize_drug_name_skill','list_run_receipts','evidence_reuse_event'}:
        return False
    if body.get('stop') or body.get('status') in FAILED:
        return False
    if row['tool_name'] in LABEL_TOOLS:
        return body.get('retrieval_status') == 'content_available' and bool(body.get('safety_sections'))
    if row['tool_name'] in {'clinical_trials_search_skill','pubmed_search_skill','pubmed_fetch_pmids_skill'}:
        return bool(body.get('trials') or body.get('articles'))
    return bool(body.get('hits')) or body.get('status') == 'success'


def read_parent_error(parent_row, read_row):
    if parent_row['tool_name'] == 'normalize_drug_name_skill':
        return 'normalization_metadata_is_not_clinical_evidence'
    parent_body = body_of(parent_row)
    read = body_of(read_row)
    partial_section = (
        parent_body.get('status') == 'partial'
        and parent_body.get('retrieval_status') == 'partial_content'
        and read.get('source_kind') == 'label_section'
        and read.get('source_selector', '').startswith('section:'))
    if not positive_evidence(parent_row) and not partial_section:
        return 'parent_receipt_has_no_successful_evidence'
    return None


def positive_evidence(row):
    if not successful(row):
        return False
    body = body_of(row)
    if row['tool_name'] in {'search_evidence','fetch_evidence_passage'}:
        return bool(body.get('hits'))
    if row['tool_name'] == 'oncokb_query_skill':
        result_class = str(body.get('result_class') or '').lower()
        if result_class == 'no_oncokb_annotation':
            return False
        return bool(
            body.get('therapy_options')
            or body.get('highest_sensitive_level')
            or body.get('highest_resistance_level')
            or result_class == 'biological_annotation_only'
            or str(body.get('oncogenic', '')).lower() not in {'', 'unknown', 'none', 'null'}
        )
    return True


def disambiguate_hit_selector(row: dict, selector: str, source_summary) -> str:
    if selector:
        return selector
    hits = body_of(row).get('hits') or []
    if len(hits) <= 1 or not isinstance(source_summary, str):
        return selector
    normalize = lambda value: ''.join(
        char for char in unicodedata.normalize('NFKC', value) if not char.isspace())
    summary = normalize(source_summary)
    if len(summary) < 12:
        return selector
    matches = []
    for index, hit in enumerate(hits, 1):
        text = hit.get('text')
        if isinstance(text, str) and summary == normalize(text):
            matches.append(index)
    return f'hit:{matches[0]}' if len(matches) == 1 else selector


def selected_source(row: dict, selector: str) -> dict:
    body = body_of(row)
    section_readable = (selector.startswith('section:') and body.get('status') in {'success','partial'}
                        and body.get('retrieval_status') in {'content_available','partial_content'})
    if not positive_evidence(row) and not section_readable:
        raise ValueError('receipt_has_no_successful_evidence_body')
    hits = body.get('hits') or []
    if selector.startswith('hit:'):
        try:
            n = int(selector.split(':', 1)[1]); hit = hits[n - 1]
        except (IndexError, ValueError):
            raise ValueError('unknown_passage_handle') from None
        if n < 1:
            raise ValueError('unknown_passage_handle')
        return {'text': hit.get('text', ''), 'provenance': hit.get('provenance'), 'kind': 'passage',
                'truncated': bool(hit.get('truncated'))}
    if selector.startswith('section:'):
        section = selector.split(':', 1)[1]
        text = body.get('safety_sections', {}).get(section)
        if not isinstance(text, str) or not text:
            raise ValueError('section_not_in_receipt')
        return {'text': text, 'provenance': body.get('source_provenance'), 'kind': 'label_section'}
    if selector:
        raise ValueError('unknown_source_selector')
    if len(hits) > 1:
        raise ValueError('choose_a_specific_passage_handle')
    if hits:
        return selected_source(row, 'hit:1')
    if row['tool_name'] in LABEL_TOOLS:
        raise ValueError('read_a_label_section_then_use_its_read_handle')
    return {'text': body.get('text') or body.get('raw_text') or json.dumps(body, ensure_ascii=False),
            'provenance': body.get('source_provenance'), 'kind': 'tool_result'}


def envelope(row: dict, context: dict, reused: bool = False) -> dict:
    body = body_of(row); handle = receipt_handle(row)
    sections = body.get('safety_sections') or {}
    small = {k: deepcopy(body[k]) for k in ['status', 'retrieval_status', 'reason', 'result_version',
            'identity', 'source', 'source_provenance', 'missing_sections', 'allowed_sections',
            'invalid_sections', 'render_sha256', 'pdf_page', 'corpus_id', 'line_range', 'interaction_found', 'interaction_status', 'retryable'] if k in body}
    small.update(handoff_version=VERSION, receipt_handle=handle, evidence_receipt_id=row['receipt_id'],
                 tool_name=row['tool_name'], reused=reused, clinical_approval=False,
                 available_sections=list(sections), body_chars=len(row['result_json']),
                 read_instruction='Use fetch_evidence_receipt with this exact handle; cite the returned evidence_handle. Never truncate receipt IDs.')
    if row['tool_name'] in LABEL_TOOLS:
        small['section_handles'] = {k: f'{handle}:section:{k}' for k in sections}
        small['section_chars'] = {k: len(v) for k, v in sections.items() if isinstance(v, str)}
    elif len(row['result_json']) <= 10000:
        small = {**body, **small}
    if body.get('hits'):
        small['hits'] = []
        # Directory entries are metadata, not read evidence handles.
        for i, hit in enumerate(body['hits'][:50], 1):
            item = deepcopy(hit)
            if row['tool_name'] == 'list_evidence_corpora':
                item = {'text':str(hit.get('text',''))[:150], 'provenance':{k:v for k,v in (hit.get('provenance') or {}).items() if k in {'corpus_id','page_count','published_at','quality_status','eligible_as_of_cutoff'}}}
            if row['tool_name'] != 'list_evidence_corpora':
                item['evidence_handle'] = f'{handle}:hit:{i}'
            if len(str(item.get('text', ''))) > 6000:
                item['text'] = item['text'][:6000]
                item['truncated'] = True
                item['read_instruction'] = 'Fetch this passage handle before relying on omitted text.'
            if row['tool_name'] != 'list_evidence_corpora':
                item['read_required'] = bool(item.get('truncated'))
                if item['read_required']:
                    item['next_read'] = {'tool_name':'fetch_evidence_receipt', 'args':{'receipt_id':item['evidence_handle'],'offset':0,'max_chars':12000}}
            small['hits'].append(item)
        # Large catalog/search output is still bounded; continuation via receipt reader.
        while len(json.dumps(small, ensure_ascii=False)) > 14000 and len(small['hits']) > 1:
            small['hits'].pop(); small['hits_truncated'] = True
        small['truncated'] = bool(body.get('truncated') or small.get('hits_truncated') or any(h.get('truncated') for h in small['hits']))
    failed_label = row['tool_name'] in LABEL_TOOLS and not sections and not successful(row)
    if failed_label:
        small['attempts'], omitted = bounded_attempts(body.get('attempts'))
        if omitted:
            small['attempts_omitted'] = omitted
        small['read_instruction'] = ('No clinical evidence body was retrieved. Link this exact receipt_handle '
                                     'only to the matching evidence_obligation execution status; do not cite it '
                                     'as a clinical CitedClaim or request a nonexistent label section.')
    small['read_required'] = bool(not failed_label and (
        row['tool_name'] in LABEL_TOOLS or small.get('truncated')
        or (not small.get('hits') and len(row['result_json']) > 10000)))
    if small['read_required']:
        small['next_read'] = {'tool_name':'fetch_evidence_receipt', 'args':{'receipt_id':handle,'offset':0,'max_chars':12000}}
    return small
