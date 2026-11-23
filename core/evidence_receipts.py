"""Execution-owned evidence receipts. No clinical interpretation or model claims."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import inspect
import json
import sqlite3
from functools import wraps
from pathlib import Path
from threading import RLock


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def digest(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def persistent_receipt_db_path(run_dir, run_id, patient_input):
    if not run_dir:
        return None
    identity = digest({
        "run_id": run_id,
        "patient_sha256": hashlib.sha256(patient_input.encode("utf-8")).hexdigest(),
    })
    return Path(run_dir) / "receipt_stores" / f"{identity}.db"


def policy_identity(context):
    return digest({key: context.get(key) for key in (
        "evidence_policy", "manifest_hashes", "clinical_as_of", "knowledge_cutoff")})


class DurableReceiptError(ValueError):
    """A persisted receipt conflicts with, or fails, its execution identity."""


class ReceiptStore:
    def __init__(self, context, scope_id, existing=(), db_path=None):
        self.context_id = policy_identity(context)
        self.scope_id = scope_id
        self.db_path = str(db_path) if db_path else None
        self.versioned_attempts = bool(context.get("evidence_handoff_version"))
        self._lock = RLock()
        self._rows = {r["receipt_id"]: deepcopy(r) for r in existing}
        self._persisted_ids = frozenset(self._rows)
        self._new = {}
        if self.db_path:
            for row in self._load_durable(context):
                receipt_id = row["receipt_id"]
                current = self._rows.get(receipt_id)
                if current is not None and current != row:
                    raise DurableReceiptError("conflicting_durable_receipt")
                if current is None:
                    self._rows[receipt_id] = row
                    self._new[receipt_id] = deepcopy(row)

    def _connect(self):
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    def _load_durable(self, context):
        path = Path(self.db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = self._connect()
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS receipts ("
                "receipt_id TEXT PRIMARY KEY, scope_id TEXT NOT NULL, payload_json TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS receipts_scope_idx ON receipts(scope_id)"
            )
            rows = connection.execute(
                "SELECT payload_json FROM receipts WHERE scope_id=? ORDER BY rowid",
                (self.scope_id,),
            ).fetchall()
            connection.commit()
        finally:
            connection.close()
        durable = []
        for (payload,) in rows:
            row = json.loads(payload)
            if not validate_receipt(row, context) or row.get("scope_id") != self.scope_id:
                raise DurableReceiptError("invalid_durable_receipt")
            durable.append(row)
        return durable

    def _write_durable(self, row):
        if not self.db_path:
            return
        payload = canonical_json(row)
        connection = self._connect()
        try:
            with connection:
                connection.execute(
                    "INSERT OR IGNORE INTO receipts(receipt_id, scope_id, payload_json) VALUES (?, ?, ?)",
                    (row["receipt_id"], self.scope_id, payload),
                )
                stored = connection.execute(
                    "SELECT scope_id, payload_json FROM receipts WHERE receipt_id=?",
                    (row["receipt_id"],),
                ).fetchone()
            if stored != (self.scope_id, payload):
                raise DurableReceiptError("conflicting_durable_receipt")
        finally:
            connection.close()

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
            self._write_durable(row)
            self._rows[row["receipt_id"]] = row
            self._new[row["receipt_id"]] = row
        return deepcopy(row)

    def get(self, receipt_id):
        with self._lock:
            row = self._rows.get(receipt_id)
            return deepcopy(row) if row is not None else None

    def is_persisted(self, receipt_id):
        return receipt_id in self._persisted_ids

    def _admit_replayed_source(self, row, context):
        if (not validate_receipt(row, context)
                or row.get("scope_id") != self.scope_id
                or row.get("tool_name") == "fetch_evidence_receipt"):
            raise ValueError("invalid_replayed_source_receipt")
        return self._admit_replayed_row(row)

    def _admit_replayed_read(self, row, context):
        if (not validate_receipt(row, context)
                or row.get("scope_id") != self.scope_id
                or row.get("tool_name") != "fetch_evidence_receipt"):
            raise ValueError("invalid_replayed_read_receipt")
        try:
            parent_id = json.loads(row["result_json"]).get("parent_receipt_id")
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("invalid_replayed_read_parent") from exc
        if not validate_receipt(self.get(parent_id), context):
            raise ValueError("missing_replayed_read_parent")
        return self._admit_replayed_row(row)

    def _admit_replayed_row(self, row):
        with self._lock:
            existing = self._rows.get(row["receipt_id"])
            if existing is not None:
                if existing != row:
                    raise ValueError("conflicting_replayed_receipt")
                return deepcopy(existing)
            self._write_durable(row)
            self._rows[row["receipt_id"]] = deepcopy(row)
            self._new[row["receipt_id"]] = deepcopy(row)
        return deepcopy(row)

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
    from skills.evidence_reliability.scripts.handoff import enabled, positive_evidence, envelope
    if enabled(context) and func.__name__ in {'fetch_evidence_receipt','list_run_receipts'}:
        return func(*args, **kwargs)
    if store is not None and enabled(context) and func.__name__ != 'fetch_evidence_receipt':
        bound = inspect.signature(func).bind(*args, **kwargs); bound.apply_defaults()
        key = canonical_json(dict(bound.arguments))
        prior = [r for r in store.rows() if r['scope_id'] == store.scope_id
                 and r['tool_name'] == func.__name__ and r['tool_args_json'] == key
                 and validate_receipt(r, context)]
        good = next((r for r in reversed(prior) if positive_evidence(r)), None)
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
        value["evidence_handle"] = row["receipt_id"]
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
    return json.dumps({"status": "success", "receipt_id": receipt_id,
                       "evidence_receipt_id": receipt_id, "evidence_handle": receipt_id,
                       "receipt_handle": receipt_id, "tool_name": row["tool_name"],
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
        from skills.evidence_reliability.scripts.binding import (
            _error, _source_contract, is_patient_record_claim,
        )
        store = context.get("_receipt_store")
        owner = store.scope_id.rsplit("/", 1)[-1] if store else claim.get("source_agent", "unknown")
        if not claim.get("claim_id"):
            claim["claim_id"] = "cl_" + hashlib.sha256(json.dumps(
                [owner, claim.get("claim"), claim.get("citation")], ensure_ascii=False,
            ).encode()).hexdigest()[:16]
        if is_patient_record_claim(claim):
            continue
        claim["verified"] = False
        receipt_id = claim.get("evidence_receipt_id")
        evidence_handle = claim.get("evidence_handle")
        if receipt_id and evidence_handle and receipt_id != evidence_handle:
            errors.append(_error(claim, owner, "conflicting_execution_handles"))
            continue
        rid = receipt_id or evidence_handle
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
                        rid = matches[0]["receipt_id"]
                except (TypeError, ValueError):
                    rid = None
        if not rid:
            errors.append(_error(claim, owner, "missing_execution_handle"))
            continue
        row = table.get(rid)
        if not validate_receipt(row, context):
            errors.append(_error(claim, owner, "unknown_or_invalid_run_handle"))
            continue
        if store and row.get("scope_id") != store.scope_id:
            errors.append(_error(claim, owner, "claim_handle_owned_by_another_specialist"))
            continue
        if row["tool_name"] == "fetch_evidence_receipt":
            from skills.evidence_reliability.scripts.handoff import (
                body_of, positive_evidence, resolve_handle,
            )
            try:
                parent_row, _ = resolve_handle(
                    rows, body_of(row).get("parent_receipt_id") or "", context)
            except (ValueError, TypeError, KeyError):
                parent_row = None
            if parent_row is None:
                errors.append(_error(
                    claim, owner, "parent_receipt_has_no_successful_evidence"))
                continue
            parent_body = body_of(parent_row)
            read = body_of(row)
            partial_section = (
                parent_body.get("status") == "partial"
                and parent_body.get("retrieval_status") == "partial_content"
                and read.get("source_kind") == "label_section"
                and read.get("source_selector", "").startswith("section:")
            )
            if not positive_evidence(parent_row) and not partial_section:
                errors.append(_error(
                    claim, owner, "parent_receipt_has_no_successful_evidence"))
                continue
        from nodes.node_citation_verify.scripts.verify_citations import (
            _is_json_tool_success, _is_search_evidence_hit,
        )
        if row["tool_name"] in {"search_evidence", "fetch_evidence_passage", "list_evidence_corpora"}:
            successful_evidence = _is_search_evidence_hit(row["result_json"])
        else:
            successful_evidence = _is_json_tool_success(
                row["result_json"], tool_name=row["tool_name"])
        claim.update(
            evidence_receipt_id=row["receipt_id"],
            evidence_handle=row["receipt_id"],
            tool_name=row["tool_name"],
            tool_args=json.loads(row["tool_args_json"]),
            tool_args_json=row["tool_args_json"],
        )
        source_contract = _source_contract(row, rows, context)
        if claim.get("citation_type") is None and source_contract:
            claim["citation_type"] = source_contract[0]
        if claim.get("verification_method") is None and source_contract:
            claim["verification_method"] = source_contract[1]
        if not successful_evidence:
            errors.append(_error(claim, owner, "receipt_has_no_successful_evidence_body"))
    return errors


def list_run_receipts(tool_name: str = '', drug_name: str = '', status: str = '', max_results: int = 20) -> str:
    """List current-run receipt handles; filter by tool, canonical drug or actual status."""
    from core.evidence_policy import current_context
    from skills.evidence_reliability.scripts.handoff import envelope, body_of, enabled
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
        if enabled(context):
            hits.append(envelope(row, context))
        else:
            hits.append({
                "receipt_handle": row["receipt_id"],
                "evidence_receipt_id": row["receipt_id"],
                "evidence_handle": row["receipt_id"],
                "tool_name": row["tool_name"],
                "status": body.get("status"),
                "retrieval_status": body.get("retrieval_status"),
                "available_sections": sorted(body.get("safety_sections") or {}),
                "identity": body.get("identity"),
                "body_chars": len(row["result_json"]),
            })
    limit = min(50, max(1, max_results))
    # Directory never returns the stored bodies or all search previews.
    keys = {'receipt_handle','evidence_receipt_id','evidence_handle','tool_name','status','retrieval_status',
            'available_sections','section_handles','identity','body_chars'}
    visible = [{k:v for k,v in h.items() if k in keys} for h in hits[-limit:]]
    for h in visible:
        if isinstance(h.get('identity'), dict):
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
    offset = max(0, offset); size = min(12000, max(1, max_chars))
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
              'read_instruction':('To continue, copy next_read.tool_name and next_read.args exactly; '
                                       'do not reuse the old offset or section. Cite evidence_handle only for this returned text.'),
              'clinical_approval':False}
    if result['read_required']:
        result['next_read'] = {'tool_name':'fetch_evidence_receipt','args':{
            'receipt_id':result['continuation_handle'],'offset':result['continuation_offset'],'max_chars':size}}
    read_row = store.record('fetch_evidence_receipt', {'receipt_id':row['receipt_id'],'offset':offset,
                            'max_chars':size,'section':section,'selector':selector}, canonical_json(result))
    result.update(evidence_handle=receipt_handle(read_row),receipt_handle=receipt_handle(read_row),
                  evidence_receipt_id=read_row['receipt_id'])
    return canonical_json(result)


def _resolve_agent_read_source(store, context, value, section):
    from skills.evidence_reliability.scripts.handoff import resolve_handle, body_of
    row, selector = resolve_handle(store.rows() if store else [], value, context)
    seen = set()
    while row['tool_name'] == 'fetch_evidence_receipt':
        if row['receipt_id'] in seen:
            raise ValueError('cyclic_read_parent')
        seen.add(row['receipt_id'])
        read_body = body_of(row)
        inherited_selector = read_body.get('source_selector', '')
        row, parent_selector = resolve_handle(
            store.rows(), read_body.get('parent_receipt_id', ''), context)
        selector = selector or inherited_selector or parent_selector
    if section and seen:
        selector = 'section:' + section
    if section:
        if selector and selector != 'section:' + section:
            raise ValueError('conflicting_source_selector')
        selector = 'section:' + section
    return row, selector


def evidence_continuation_plan(intervals, source_handle):
    """Return the first uncovered source gap, or the disclosed tail continuation."""
    ranges = sorted((item['offset'], item['end']) for item in intervals)
    covered = []
    for start, end in ranges:
        if covered and start <= covered[-1][1]:
            covered[-1][1] = max(covered[-1][1], end)
        else:
            covered.append([start, end])
    latest = max(intervals, key=lambda item: (item['end'], item['offset']))
    gap = None
    if covered and covered[0][0] > 0:
        gap = (0, covered[0][0])
    elif covered:
        for index in range(1, len(covered)):
            if covered[index][0] > covered[index - 1][1]:
                gap = (covered[index - 1][1], covered[index][0])
                break
    if gap is not None:
        start, end = gap
        return {
            'next_read': {'tool_name': 'fetch_evidence_receipt', 'args': {
                'receipt_id': source_handle, 'offset': start,
                'max_chars': min(12000, end - start)}},
            'fully_read': False, 'gap_repair': True,
        }
    if latest['continuation_offset'] is not None:
        next_read = deepcopy(latest.get('next_read')) or {
            'tool_name': 'fetch_evidence_receipt', 'args': {
                'receipt_id': source_handle, 'offset': latest['continuation_offset'],
                'max_chars': 12000}}
        return {'next_read': next_read, 'fully_read': False, 'gap_repair': False}
    return {'next_read': None, 'fully_read': True, 'gap_repair': False}


class AgentReceiptReadCache:
    """Normalize agent reads against immutable receipts without changing replay APIs."""

    def __init__(self, store, context):
        self.store = store
        self.context = context
        self.exact = {}
        self.sources = {}
        self.hydrated = False

    @staticmethod
    def source_key(body):
        return body.get('parent_receipt_id'), body.get('source_selector') or ''

    def register(self, body, serialized):
        if body.get('status') != 'success' or not isinstance(body.get('text'), str):
            return
        try:
            row = self.store.get(body.get('evidence_receipt_id', ''))
            args = json.loads(row['tool_args_json']) if row and row['tool_name'] == 'fetch_evidence_receipt' else {}
            offset = int(body['offset'])
            size = int(args.get('max_chars', 12000))
        except (KeyError, TypeError, ValueError):
            return
        key = self.source_key(body)
        if not key[0]:
            return
        scope_id = row.get('scope_id') if row else self.store.scope_id
        exact_key = (scope_id, *key, offset, size)
        self.exact[exact_key] = serialized
        intervals = self.sources.setdefault(key, [])
        identity = (offset, size, body.get('evidence_handle'))
        if not any(item['identity'] == identity for item in intervals):
            intervals.append({
                'identity': identity, 'scope_id': scope_id,
                'offset': offset, 'end': offset + len(body['text']),
                'continuation_offset': body.get('continuation_offset'),
                'next_read': deepcopy(body.get('next_read')),
                'continuation_handle': body.get('continuation_handle'),
                'evidence_handle': body.get('evidence_handle'),
            })

    def hydrate(self):
        if self.hydrated:
            return
        self.hydrated = True
        from skills.evidence_reliability.scripts.handoff import body_of, receipt_handle
        for row in self.store.rows() if self.store else []:
            if row.get('tool_name') != 'fetch_evidence_receipt' or not validate_receipt(row, self.context):
                continue
            body = body_of(row)
            if body.get('status') == 'success':
                body.update(evidence_handle=receipt_handle(row), receipt_handle=receipt_handle(row),
                            evidence_receipt_id=row['receipt_id'])
            self.register(body, canonical_json(body))

    def rejection(self, receipt_id, next_read, fully_read=False):
        return canonical_json({
            'status': 'error', 'reason': 'non_contiguous_receipt_read',
            'requested_handle': receipt_id, 'next_read': next_read,
            'source_already_fully_read': fully_read,
            'recovery': (
                'Use an exact previously executed window or the disclosed next_read. '
                'Changing max_chars does not authorize an overlapping or skipped window.'
            ),
        })

    def read(self, receipt_id, offset, max_chars, section):
        self.hydrate()
        offset = max(0, int(offset or 0))
        size = min(12000, max(1, int(max_chars)))
        try:
            parent, selector = _resolve_agent_read_source(
                self.store, self.context, receipt_id, section)
        except (ValueError, TypeError):
            return fetch_evidence_receipt(receipt_id, offset, size, section)
        key = (parent['receipt_id'], selector)
        exact_key = (self.store.scope_id, *key, offset, size)
        if exact_key in self.exact:
            return self.exact[exact_key]
        intervals = self.sources.get(key, [])
        owned_intervals = [item for item in intervals if item['scope_id'] == self.store.scope_id]
        latest = max(owned_intervals, key=lambda item: (item['end'], item['offset']), default=None)
        source_handle = ((latest or {}).get('continuation_handle') or receipt_id)
        plan = evidence_continuation_plan(owned_intervals, source_handle) if owned_intervals else {
            'next_read': {'tool_name': 'fetch_evidence_receipt', 'args': {
                'receipt_id': receipt_id, 'offset': 0, 'max_chars': 12000}},
            'fully_read': False, 'gap_repair': False}
        expected = plan['next_read']['args'] if plan['next_read'] else None
        known_exact = any(item['identity'][0] == offset
                          and item['identity'][1] == size for item in intervals)
        if not known_exact:
            valid_offset = expected is not None and offset == expected['offset']
            valid_gap_size = not plan['gap_repair'] or size <= expected['max_chars']
            if not valid_offset or not valid_gap_size:
                return self.rejection(receipt_id, deepcopy(plan['next_read']), plan['fully_read'])
        result = fetch_evidence_receipt(receipt_id, offset, size, section)
        try:
            body = json.loads(result)
        except (TypeError, ValueError):
            return result
        self.register(body, result)
        return result


@wraps(fetch_evidence_receipt)
def scoped_receipt_reader(receipt_id: str, offset: int = 0, max_chars: int = 12000, section: str = '') -> str:
    """Read exact evidence windows with cache hits and disclosed continuation only."""
    from core.evidence_policy import current_context
    from skills.evidence_reliability.scripts.handoff import enabled
    context = current_context()
    if not enabled(context) or context.get('_receipt_store') is None:
        return fetch_evidence_receipt(receipt_id, offset, max_chars, section)
    store = context['_receipt_store']
    cache = getattr(store, '_agent_read_cache', None)
    if cache is None:
        cache = AgentReceiptReadCache(store, context)
        store._agent_read_cache = cache
    return cache.read(receipt_id, offset, max_chars, section)


scoped_receipt_reader.__doc__ = (
    "Read an exact run evidence handle. Identical normalized windows reuse the executed result. "
    "Start at offset 0, then use only the returned next_read; overlapping or skipped offsets "
    "return non_contiguous_receipt_read. Cite evidence_handle directly from the evidence workset."
)
