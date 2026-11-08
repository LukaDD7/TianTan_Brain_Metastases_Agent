"""Bind clinical claims to actual executed sources; never judge clinical support."""
import hashlib
import json
from .handoff import resolve_handle, selected_source, body_of, LABEL_TOOLS, receipt_handle
from .section_snapshot import aggregated_section_text

# A label-section claim's support text may carry the complete section only when
# this run's reads covered that section end-to-end. Larger sections keep the
# windowed citation: demanding dozens of continuation reads of a very large
# section is a specialist-skill workload decision, not a binding gate.
_SECTION_READ_COMPLETE_LIMIT = 24000


def bind_one(claim, rows, context):
    store = context.get('_receipt_store'); owner = store.scope_id.rsplit('/', 1)[-1] if store else claim.get('source_agent', 'unknown')
    if not claim.get('claim_id'):
        claim['claim_id'] = 'cl_' + hashlib.sha256(json.dumps([owner,claim.get('claim'),claim.get('citation')],ensure_ascii=False).encode()).hexdigest()[:16]
    # Patient observations do not require an external receipt. Never classify an external handle as a fact.
    if claim.get('evidence_level') == 'N/A' and not claim.get('evidence_handle') and claim.get('tool_name') in {None,'','patient_record'}:
        return None
    claim['verified'] = False
    value = claim.get('evidence_handle') or claim.get('evidence_receipt_id')
    if not value:
        value = _exact_executed_call(claim, rows, context, store)
    if not value:
        return _error(claim, owner, 'missing_execution_handle')
    try:
        row, selector = resolve_handle(rows, value, context)
        if store and row['scope_id'] != store.scope_id and owner != 'evidence-auditor':
            raise ValueError('claim_handle_owned_by_another_specialist')
        if row['tool_name'] in LABEL_TOOLS:
            raise ValueError('read_label_section_then_cite_returned_evidence_handle')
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
            from .handoff import successful
            parent_body = body_of(parent_row); read = body_of(row)
            partial_section = (parent_body.get('status') == 'partial'
                and parent_body.get('retrieval_status') == 'partial_content'
                and read.get('source_kind') == 'label_section'
                and read.get('source_selector','').startswith('section:'))
            if not successful(parent_row) and not partial_section:
                raise ValueError('parent_receipt_has_no_successful_evidence')
            # A label-section read that stopped mid-section leaves the cited
            # window blind to the unread remainder: the claim's support text
            # would overstate what was actually read. Require the run to have
            # read the whole section (via continuation_offset reads of the
            # same source selector) before the claim can cite this read.
            if (partial_section or read.get('source_kind') == 'label_section') \
                    and _section_read_incomplete(rows, row, context):
                raise ValueError('read_remaining_section_before_citing_label_section')
        claim.update(evidence_receipt_id=row['receipt_id'],evidence_handle=value,
                     tool_name=row['tool_name'],tool_args=json.loads(row['tool_args_json']),
                     tool_args_json=row['tool_args_json'],source_agent=row['scope_id'].rsplit('/',1)[-1],
                     source_core_summary=_claim_snapshot_text(rows, row, source, context),
                     source_provenance=source.get('provenance'),
                     physical_replay_status='not_checked')
        return None
    except (ValueError, TypeError, KeyError) as exc:
        return _error(claim, owner, str(exc))


def _claim_snapshot_text(rows, read_row, source, context):
    """Snapshot text for a bound claim.

    A fully-covered label-section citation carries the joined text of every
    read window of that section: the claim may rely on details (e.g. dose
    reduction triggers) that live outside the single cited window, and the
    per-claim auditor judges support against exactly this snapshot. Any other
    source keeps the cited window's text.
    """
    if read_row['tool_name'] == 'fetch_evidence_receipt':
        parent = body_of(read_row).get('parent_receipt_id')
        if parent:
            try:
                parent_row, _ = resolve_handle(rows, parent, context)
            except ValueError:
                return source['text']
            selector = body_of(read_row).get('source_selector', '')
            aggregate = aggregated_section_text(rows, read_row, parent_row, selector)
            if aggregate is not None:
                return aggregate
    return source['text']


def _error(claim, owner, reason):
    claim['physical_replay_status'] = 'failed'
    claim['verification_warning'] = reason
    recovery = ('Fix: call list_run_receipts to find the exact executed search/label receipt; then call '
                'fetch_evidence_receipt with that receipt_id (and the hit/section selector) to READ the '
                'source text; then set the claim\'s evidence_handle to the read receipt\'s returned '
                'evidence_handle. A search hit handle (…:hit:N) is not a read handle. If no supporting '
                'source exists, remove or qualify the claim and disclose that.')
    if reason == 'read_remaining_section_before_citing_label_section':
        recovery = ('Fix: the cited label section was only partially read. Re-read the SAME source '
                    'handle with fetch_evidence_receipt(receipt_id=…, offset=continuation_offset, '
                    'max_chars=6000) starting from offset 0 and continuing until continuation_offset '
                    'is null, then cite the FIRST read receipt\'s evidence_handle (Python recomputes '
                    'coverage across all reads of that section). Alternatively narrow the claim to '
                    'only the actually read window.')
    return {'claim_id':claim['claim_id'],'owner':owner,'reason':reason,
            'source_handle':claim.get('evidence_handle') or claim.get('evidence_receipt_id'),
            'recovery':recovery}


def _section_read_incomplete(rows, read_row, context):
    """True when the cited label-section read stopped before the section end.

    Only reads of the SAME source (parent receipt) and selector count toward
    coverage; off-set windows that together cover [0, section length) close the
    gap. Sections above _SECTION_READ_COMPLETE_LIMIT stay citable from a single
    window (windowed citation), so this gate never demands unbounded paging.
    """
    read = body_of(read_row)
    selector = read.get('source_selector', '')
    parent_id = read.get('parent_receipt_id', '')
    if not selector.startswith('section:'):
        return False
    try:
        parent_row, _ = resolve_handle(rows, parent_id, context)
    except ValueError:
        return False
    try:
        source = selected_source(parent_row, selector)
    except ValueError:
        return False
    total = len(source['text'])
    if total <= _SECTION_READ_COMPLETE_LIMIT:
        # Small enough that full coverage is a reasonable binding requirement.
        pass
    else:
        # Very large sections keep windowed citations; nothing to require here.
        return False
    covered = []
    for row in rows:
        if row['tool_name'] != 'fetch_evidence_receipt':
            continue
        body = body_of(row)
        if body.get('parent_receipt_id') != parent_id or body.get('source_selector') != selector:
            continue
        offset = body.get('offset')
        text = body.get('text')
        if isinstance(offset, int) and isinstance(text, str):
            covered.append((offset, offset + len(text)))
    covered.sort()
    merged = []
    for start, end in covered:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    # Coverage must be contiguous from the section start (offset 0) through the
    # section end: a read chain that skips the beginning leaves the cited window
    # overstating what the run actually read, exactly like a mid-section stop.
    covered_from_start = bool(merged) and merged[0][0] <= 0
    reach = merged[0][1] if merged else 0
    return (not covered_from_start) or reach < total


def _exact_executed_call(claim, rows, context, store):
    """Compatibility only: recover a uniquely executed call, never infer from prose."""
    import inspect
    from core.evidence_receipts import canonical_json, validate_receipt
    from nodes.node_citation_verify.scripts.verify_citations import CITATION_TOOL_REGISTRY, _normalize_replay_tool_args
    tool = claim.get('tool_name'); fn = CITATION_TOOL_REGISTRY.get(tool)
    args = claim.get('tool_args')
    if args is None:
        try:
            args = json.loads(claim.get('tool_args_json') or 'null')
        except ValueError:
            return None
    if fn is None or not isinstance(args, dict) or tool == 'fetch_evidence_receipt':
        return None
    def normalized(value):
        bound = inspect.signature(fn).bind(**_normalize_replay_tool_args(tool,value))
        bound.apply_defaults(); return canonical_json(dict(bound.arguments))
    try:
        key = normalized(args); candidates = []
        for row in rows:
            if row['tool_name'] != tool or not validate_receipt(row,context):
                continue
            if store and row['scope_id'] != store.scope_id:
                continue
            if normalized(json.loads(row['tool_args_json'])) == key:
                candidates.append(row)
        if len(candidates) == 1:
            return receipt_handle(candidates[0])
    except (ValueError,TypeError):
        return None
    return None
