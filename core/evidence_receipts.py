"""Execution-owned evidence receipts. No clinical interpretation or model claims."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import inspect
import json
from threading import RLock


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def digest(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def policy_identity(context):
    return digest({key: context.get(key) for key in (
        "evidence_policy", "manifest_hashes", "clinical_as_of", "knowledge_cutoff")})


class ReceiptStore:
    def __init__(self, context, scope_id, existing=()):
        self.context_id = policy_identity(context)
        self.scope_id = scope_id
        self.versioned_attempts = bool(context.get("evidence_handoff_version"))
        self._lock = RLock()
        self._rows = {r["receipt_id"]: deepcopy(r) for r in existing}
        self._new = {}

    def record(self, name, arguments, result):
        body = result if isinstance(result, str) else canonical_json(result)
        row = {"scope_id": self.scope_id, "policy_sha256": self.context_id,
               "tool_name": name, "tool_args_json": canonical_json(arguments),
               "result_json": body, "result_sha256": hashlib.sha256(body.encode()).hexdigest()}
        with self._lock:
            if self.versioned_attempts:
                row['attempt_ordinal'] = 1 + sum(r.get('scope_id') == self.scope_id and r.get('tool_name') == name
                    and r.get('tool_args_json') == row['tool_args_json'] for r in self._rows.values())
            row["receipt_id"] = "er_" + digest(row)
            self._rows[row["receipt_id"]] = row
            self._new[row["receipt_id"]] = row
        return deepcopy(row)

    def get(self, receipt_id):
        with self._lock:
            row = self._rows.get(receipt_id)
            return deepcopy(row) if row is not None else None

    def rows(self):
        with self._lock:
            return deepcopy(list(self._rows.values()))

    def new_rows(self):
        with self._lock:
            return deepcopy(list(self._new.values()))


def validate_receipt(row, context):
    if not isinstance(row, dict):
        return False
    data = {k: v for k, v in row.items() if k != "receipt_id"}
    return (row.get("policy_sha256") == policy_identity(context)
            and (not context.get("receipt_run_id") or str(row.get("scope_id", "")).startswith(context["receipt_run_id"] + "/"))
            and isinstance(row.get("result_json"), str)
            and hashlib.sha256(row["result_json"].encode()).hexdigest() == row.get("result_sha256")
            and row.get("receipt_id") == "er_" + digest(data))


def call_with_receipt(func, context, args, kwargs):
    """Capture full actual arguments and result, then expose only its identifier."""
    store = context.get("_receipt_store")
    from skills.evidence_reliability.scripts.handoff import enabled, successful, envelope
    if enabled(context) and func.__name__ in {'fetch_evidence_receipt','list_run_receipts'}:
        return func(*args, **kwargs)
    if store is not None and enabled(context) and func.__name__ != 'fetch_evidence_receipt':
        bound = inspect.signature(func).bind(*args, **kwargs); bound.apply_defaults()
        key = canonical_json(dict(bound.arguments))
        prior = [r for r in store.rows() if r['scope_id'] == store.scope_id
                 and r['tool_name'] == func.__name__ and r['tool_args_json'] == key
                 and validate_receipt(r, context)]
        good = next((r for r in reversed(prior) if successful(r)), None)
        if good is not None or len(prior) >= 2:
            return canonical_json(envelope(good or prior[-1], context, reused=True))
        # v1 uses actual receipts as the cache, with at most two attempts for failures.
        func = getattr(func, '_dedup_original', func)
    try:
        result = func(*args, **kwargs)
    except Exception as exc:
        if store is not None:
            bound = inspect.signature(func).bind(*args, **kwargs)
            bound.apply_defaults()
            store.record(func.__name__, dict(bound.arguments), canonical_json({"status": "error", "reason": type(exc).__name__}))
        raise
    return record_result(func, context, args, kwargs, result)


def record_result(func, context, args, kwargs, result):
    store = context.get("_receipt_store")
    if store is None or func.__name__ in {"fetch_evidence_receipt", "list_run_receipts"}:
        return result
    bound = inspect.signature(func).bind(*args, **kwargs)
    bound.apply_defaults()
    row = store.record(func.__name__, dict(bound.arguments), result)
    from skills.evidence_reliability.scripts.handoff import enabled, envelope
    if enabled(context):
        value = envelope(row, context)
        return canonical_json(value) if isinstance(result, str) else value
    try:
        value = json.loads(result) if isinstance(result, str) else deepcopy(result)
    except (ValueError, TypeError):
        value = {"raw_text": str(result)}
    if isinstance(value, dict):
        value["evidence_receipt_id"] = row["receipt_id"]
        return json.dumps(value, ensure_ascii=False) if isinstance(result, str) else value
    return result


def fetch_evidence_receipt(receipt_id: str, offset: int = 0, max_chars: int = 12000, section: str = "") -> str:
    """Read an actual run result; optionally select a label section, then paginate."""
    from core.evidence_policy import current_context
    context = current_context()
    store = context.get("_receipt_store")
    from skills.evidence_reliability.scripts.handoff import enabled
    if enabled(context):
        return _fetch_v1(store, context, receipt_id, offset, max_chars, section)
    row = store.get(receipt_id) if store is not None else None
    if not validate_receipt(row, context):
        return json.dumps({"status": "error", "reason": "unknown_or_invalid_run_receipt"})
    offset, size = max(0, offset), min(12000, max(1, max_chars))
    body = row["result_json"]
    try:
        result = json.loads(body)
    except ValueError:
        result = {}
    sections = result.get("safety_sections", {}) if isinstance(result, dict) else {}
    if section:
        if not isinstance(sections, dict) or not isinstance(sections.get(section), str):
            return json.dumps({"status": "error", "reason": "section_not_in_receipt", "receipt_id": receipt_id,
                               "available_sections": sorted(sections) if isinstance(sections, dict) else []})
        body = sections[section]
    return json.dumps({"status": "success", "receipt_id": receipt_id, "tool_name": row["tool_name"],
                       "tool_args_json": row["tool_args_json"], "result_sha256": row["result_sha256"],
                       "selected_section": section or None,
                       "available_sections": sorted(sections) if isinstance(sections, dict) else [],
                       "original_retrieval_status": result.get("retrieval_status") if isinstance(result, dict) else None,
                       "source_provenance": result.get("source_provenance") if isinstance(result, dict) else None,
                       "offset": offset, "text": body[offset:offset + size],
                       "continuation_offset": offset + size if offset + size < len(body) else None}, ensure_ascii=False)


def bind_claim_receipts(claims, rows, context):
    """Restore execution metadata without promoting semantic or clinical support."""
    table = {r.get("receipt_id"): r for r in rows}
    errors = []
    for claim in claims:
        from skills.evidence_reliability.scripts.handoff import enabled
        if enabled(context):
            from skills.evidence_reliability.scripts.binding import bind_one
            error = bind_one(claim, rows, context)
            if error:
                errors.append(error)
            continue
        rid = claim.get("evidence_receipt_id")
        if not rid and claim.get("tool_name"):
            # Legacy-shaped claims may omit the handle. Recover only a unique,
            # exact executed call after applying the real function defaults.
            # This never creates evidence from the model's recollection alone.
            from nodes.node_citation_verify.scripts.verify_citations import CITATION_TOOL_REGISTRY, _normalize_replay_tool_args
            fn = CITATION_TOOL_REGISTRY.get(claim["tool_name"])
            args = claim.get("tool_args")
            if args is None:
                try:
                    args = json.loads(claim.get("tool_args_json") or "null")
                except ValueError:
                    args = None
            if fn is not None and isinstance(args, dict):
                try:
                    normalized = _normalize_replay_tool_args(claim["tool_name"], args)
                    bound = inspect.signature(fn).bind(**normalized)
                    bound.apply_defaults()
                    store = context.get("_receipt_store")
                    scope = store.scope_id if store else None
                    def recorded_arguments(row):
                        try:
                            saved = inspect.signature(fn).bind(**json.loads(row['tool_args_json']))
                            saved.apply_defaults()
                            return canonical_json(dict(saved.arguments))
                        except (ValueError, TypeError):
                            return None
                    matches = [r for r in rows if r.get("tool_name") == claim["tool_name"]
                               and (not scope or r.get("scope_id") == scope)
                               and validate_receipt(r, context)
                               and recorded_arguments(r) == canonical_json(dict(bound.arguments))]
                    if len(matches) == 1:
                        rid = claim["evidence_receipt_id"] = matches[0]["receipt_id"]
                except (TypeError, ValueError):
                    rid = None
        if not rid:
            continue
        row = table.get(rid)
        if not validate_receipt(row, context):
            claim["verified"] = False
            errors.append(f"{claim.get('claim_id')}: invalid evidence_receipt_id")
            continue
        claim["tool_name"] = row["tool_name"]
        claim["tool_args"] = json.loads(row["tool_args_json"])
        claim["tool_args_json"] = row["tool_args_json"]
        claim["verified"] = False
    return errors


def list_run_receipts(tool_name: str = '', drug_name: str = '', status: str = '', max_results: int = 20) -> str:
    """List current-run receipt handles; filter by tool, canonical drug or actual status."""
    from core.evidence_policy import current_context
    from skills.evidence_reliability.scripts.handoff import envelope, body_of
    from skills.evidence_reliability.scripts.identity import drug_key
    context = current_context(); store = context.get('_receipt_store'); hits = []
    for row in store.rows() if store else []:
        if not validate_receipt(row, context) or (tool_name and row['tool_name'] != tool_name):
            continue
        body = body_of(row)
        if status and body.get('status') != status:
            continue
        if drug_name:
            name = (body.get('identity') or {}).get('canonical_name') or body.get('canonical_drug_name')
            if not name or drug_key(drug_name)[0] != drug_key(name)[0]:
                continue
        hits.append(envelope(row, context))
    limit = min(50, max(1, max_results))
    # Directory never returns the stored bodies or all search previews.
    keys = {'receipt_handle','evidence_receipt_id','tool_name','status','retrieval_status',
            'available_sections','section_handles','identity','body_chars'}
    visible = [{k:v for k,v in h.items() if k in keys} for h in hits[-limit:]]
    for h in visible:
        if 'identity' in h:
            h['identity'] = {k:v for k,v in h['identity'].items() if k in {'canonical_name','route','jurisdiction','source_version'}}
    while len(canonical_json(visible)) > 7000 and len(visible) > 1:
        visible.pop(0)
    return canonical_json({'status':'success','receipts':visible,
                           'total_matches':len(hits),'truncated':len(hits)>len(visible),'clinical_approval':False})


def _fetch_v1(store, context, value, offset, max_chars, section):
    from skills.evidence_reliability.scripts.handoff import resolve_handle, selected_source, body_of, receipt_handle
    try:
        row, selector = resolve_handle(store.rows() if store else [], value, context)
    except ValueError:
        return canonical_json({'status':'error','reason':'unknown_or_invalid_run_receipt',
                               'recovery':'Use list_run_receipts to select an exact handle. Never shorten a full ID.'})
    requested_handle = value
    seen = set()
    while row['tool_name'] == 'fetch_evidence_receipt':
        if row['receipt_id'] in seen:
            return canonical_json({'status':'error','reason':'cyclic_read_parent'})
        seen.add(row['receipt_id']); read_body = body_of(row)
        inherited_selector = read_body.get('source_selector','')
        try:
            row, parent_selector = resolve_handle(store.rows(), read_body.get('parent_receipt_id',''), context)
        except ValueError:
            return canonical_json({'status':'error','reason':'invalid_read_parent'})
        selector = selector or inherited_selector or parent_selector
    body = body_of(row)
    # A read alias selects the same registered source; an explicit new section is transparent.
    if section and seen:
        selector = 'section:' + section
    if section:
        if selector and selector != 'section:' + section:
            return canonical_json({'status':'error','reason':'conflicting_source_selector'})
        selector = 'section:' + section
    try:
        source = selected_source(row, selector) if selector else None
    except ValueError as exc:
        return canonical_json({'status':'error','reason':str(exc),'receipt_handle':receipt_handle(row),
                               'available_sections':list(body.get('safety_sections') or {}),
                               'recovery':'List successful receipts for this drug and choose a section handle.'})
    text = source['text'] if source else row['result_json']
    offset = max(0, offset); size = min(6000, max(1, max_chars))
    if offset >= len(text):
        return canonical_json({'status':'error','reason':'offset_out_of_range','body_chars':len(text)})
    part = text[offset:offset+size]
    result = {'status':'success','requested_handle':requested_handle,'resolved_source_handle':receipt_handle(row),
              'parent_receipt_id':row['receipt_id'],'source_selector':selector,
              'origin_tool_name':row['tool_name'],'origin_tool_args_json':row['tool_args_json'],
              'original_retrieval_status':body.get('retrieval_status'),
              'available_sections':list(body.get('safety_sections') or {}),
              'source_provenance':source.get('provenance') if source else body.get('source_provenance'),
              'source_kind':source.get('kind') if source else 'raw_body',
              'offset':offset,'text':part,'text_sha256':hashlib.sha256(part.encode()).hexdigest(),
              'continuation_offset':offset+size if offset+size<len(text) else None,
              'truncated':offset+size<len(text),
              'read_required':offset+size<len(text),
              'source_is_excerpt':bool(source and source.get('truncated')),
              'continuation_handle':receipt_handle(row)+(':'+selector if selector else ''),
              'read_instruction':'Continue with continuation_handle and continuation_offset; cite evidence_handle for only this returned text.',
              'clinical_approval':False}
    if result['read_required']:
        result['next_read'] = {'tool_name':'fetch_evidence_receipt','args':{
            'receipt_id':result['continuation_handle'],'offset':result['continuation_offset'],'max_chars':size}}
    read_row = store.record('fetch_evidence_receipt', {'receipt_id':row['receipt_id'],'offset':offset,
                            'max_chars':size,'section':section,'selector':selector}, canonical_json(result))
    result.update(evidence_handle=receipt_handle(read_row),receipt_handle=receipt_handle(read_row),
                  evidence_receipt_id=read_row['receipt_id'])
    return canonical_json(result)
