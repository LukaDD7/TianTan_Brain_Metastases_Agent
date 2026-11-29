"""Deterministic evidence retrieval over the corpus catalog.

LLM-facing functions:
- `search_evidence`: passage-window retrieval over local guideline text.
- `list_evidence_corpora`: discover in-scope guideline corpus ids.
- `fetch_evidence_passage`: re-open a physical line range by corpus id.

Factories close over per-SA scope at registration time.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
from functools import lru_cache, wraps
from typing import Callable

from ..contracts import (
    EvidenceHit,
    Intent,
    Provenance,
    ScopeBinding,
    ScopeSpec,
    SearchEvidenceInput,
    SearchEvidenceResult,
    StopSignal,
    Tier,
    TumorContext,
)
from . import corpus_catalog as cat
from .corpus_catalog import CorpusEntry, by_scope, by_tier

# Window of lines emitted around each hit (1-indexed inclusive).
_WINDOW_BEFORE = 2
_WINDOW_AFTER = 4
_MAX_FETCH_LINES = 100
_MAX_SEARCH_HITS = 50


# --- Helpers ---------------------------------------------------------------

def _stop(reason: str, message: str, route_to: str | None = None) -> StopSignal:
    return StopSignal(reason=reason, message=message, route_to=route_to)


_STOPWORDS = frozenset({
    "the", "a", "an", "and", "or", "for", "of", "to", "in", "on", "with",
    "by", "is", "are", "be", "as", "at", "from",
})


@lru_cache(maxsize=1)
def _drug_alias_groups():
    path = cat._REPO_ROOT / "skills/molecular_evidence_tools/data/drug_name_aliases.json"
    return [tuple(dict.fromkeys(str(a).casefold() for a in [e["canonical_name"], *e["aliases"]])) for e in json.loads(path.read_text())["entries"]]


def _tokenize(query: str) -> list[str]:
    known = {a for group in _drug_alias_groups() for a in group}
    # Preserve drug names embedded in an unspaced Chinese clinical question.
    for name in sorted((a for a in known if re.fullmatch(r"[\u4e00-\u9fff]+", a)), key=len, reverse=True):
        query = query.replace(name, f" {name} ")
    for name in _QUERY_ALIASES:
        query = query.replace(name, f" {name} ")
    raw = re.findall(r"[a-zA-Z0-9]+(?:[.-][a-zA-Z0-9]+)*|[\u4e00-\u9fff]+", query.casefold())
    tokens = []
    for token in raw:
        if len(token) < 2 or token in _STOPWORDS:
            continue
        if re.fullmatch(r"[\u4e00-\u9fff]{7,}", token) and token not in known:
            tokens.extend(token[i:i+2] for i in range(len(token)-1))
        else:
            tokens.append(token)
    return list(dict.fromkeys(tokens))


def _catalog_errors(func):
    @wraps(func)
    def wrapped(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except (ValueError, OSError) as exc:
            return SearchEvidenceResult(stop=_stop("source_hash_mismatch", f"Pinned catalog unavailable: {type(exc).__name__}; repair the snapshot, do not use preserved text as verified evidence.")).model_dump_json()
    return wrapped


_QUERY_ALIASES = {
    "肾功能": ("renal", "kidney", "肾功能"),
    "减量": ("dose reduction", "dose adjustment", "减量"),
    "骨髓抑制": ("myelosuppression", "neutropenia", "骨髓抑制"),
    "鞘内": ("intrathecal", "鞘内"),
    "脑膜转移": ("leptomeningeal", "脑膜转移"),
}


def _variants(token):
    for group in _drug_alias_groups():
        if token in group:
            return group
    return _QUERY_ALIASES.get(token, (token,))


def _provenance(entry, start, end):
    result = Provenance(corpus_id=entry.corpus_id, path=str(entry.path), line_range=(start, end),
                      tier_hit=entry.tier, document_id=entry.document_id,
                      source_sha256=entry.source_sha256, source_version=entry.source_version,
                      published_at=entry.published_at,
                      text_sha256=entry.text_sha256,
                      pdf_pages=[entry.pdf_page] if entry.pdf_page else [], block_id=entry.block_id,
                      extraction_version="pdftotext-layout-or-vision-reviewed-1" if entry.manifest_id else None,
                      quality_status=entry.quality_status, quality_flags=list(entry.quality_flags),
                      page_count=entry.page_count, eligible_as_of_cutoff=entry.eligible_as_of_cutoff)
    if entry.full_manifest_path:
        from skills.full_pdf_evidence.scripts.runtime import load_snapshot, connection
        manifest = load_snapshot(entry.full_manifest_path)
        with connection(entry.full_manifest_path, manifest) as db:
            result.pdf_pages = [r[0] for r in db.execute(
                'SELECT pdf_page FROM pages WHERE corpus_id=? AND start_line<=? AND end_line>=? ORDER BY pdf_page',
                (entry.corpus_id,end,start))]
        result.index_sha256 = manifest['index_sha256']
        result.extraction_version = 'full-pdf-native-ocr-layout-1'
    return result


def _read_source(entry):
    raw = entry.path.read_bytes()
    if entry.text_sha256 and hashlib.sha256(raw).hexdigest() != entry.text_sha256:
        raise ValueError("source_hash_mismatch")
    if entry.pdf_path and entry.source_sha256:
        if hashlib.sha256(entry.pdf_path.read_bytes()).hexdigest() != entry.source_sha256:
            raise ValueError("source_hash_mismatch")
    return raw.decode("utf-8")


def _corpus_permitted(entry: CorpusEntry, allowed_scopes: dict[str, bool] | None) -> bool:
    """Return whether an entry is visible under the bound per-SA scope."""
    if allowed_scopes is None:
        return True
    if allowed_scopes.get("*", False):
        return True
    return any(allowed_scopes.get(scope, False) for scope in entry.tumor_scope)


def _score_window(window_lc: str, query_lc: str, tokens: list[str]) -> tuple[bool, tuple[int, int, int, int]]:
    """Score a window deterministically.

    Matching is deliberately broader than the old single-physical-line AND:
    - exact query phrase anywhere in the window is a strong match;
    - all query tokens in the window is a match;
    - for longer natural-language queries, partial term coverage is allowed
      when at least two meaningful terms are present.

    The tuple is sorted descending by callers. It is pure lexical scoring,
    not semantic retrieval.
    """
    if not tokens:
        found = query_lc in window_lc
        return found, (1 if found else 0, 0, 0, 0)

    phrase = 1 if query_lc and query_lc in window_lc else 0
    subjects = [t for t in tokens if any(t in group for group in _drug_alias_groups())]
    if any(not any(v in window_lc for v in _variants(t)) for t in subjects):
        return False, (0, 0, 0, 0)
    matched = sum(1 for tok in tokens if any(v in window_lc for v in _variants(tok)))
    all_terms = 1 if matched == len(tokens) else 0
    if len(tokens) == 1:
        required = 1
    elif len(tokens) <= 3:
        required = len(tokens)
    else:
        required = max(2, (len(tokens) + 1) // 2)
    found = bool(phrase or all_terms or matched >= required)
    # Prefer exact phrase, then higher term coverage, then all-token windows,
    # then shorter windows. The final start-line tiebreak is applied outside.
    return found, (phrase, matched, all_terms, -len(window_lc))


def _scan_corpus(entry: CorpusEntry, needle: str, remaining: int) -> tuple[list[EvidenceHit], int]:
    """Case-insensitive passage-window scan of a single .md file.

    Deterministic: tokenize the query, score fixed line windows, and return
    windows with explicit physical provenance. This preserves grep-like
    discoverability without exposing shell commands to the model.
    """
    if remaining <= 0:
        return [], 0
    text = _read_source(entry)
    lines = text.splitlines()
    tokens = _tokenize(needle)
    needle_lc = needle.lower()
    scored: list[tuple[tuple[int, int, int, int], int, EvidenceHit]] = []
    for idx, line in enumerate(lines, start=1):
        start = max(1, idx - _WINDOW_BEFORE)
        end = min(len(lines), idx + _WINDOW_AFTER)
        window = "\n".join(lines[start - 1 : end])
        found, score = _score_window(window.lower(), needle_lc, tokens)
        if found:
            scored.append(
                (
                    score,
                    start,
                    EvidenceHit(
                        text=window,
                        provenance=_provenance(entry, start, end),
                    ),
                )
            )

    scored.sort(key=lambda item: (item[0], -item[1]), reverse=True)

    deduped: list[tuple[tuple[int, int, int, int], int, EvidenceHit]] = []
    seen_ranges: set[tuple[int, int]] = set()
    for score, start, hit in scored:
        line_range = tuple(hit.provenance.line_range)
        if line_range in seen_ranges:
            continue
        seen_ranges.add(line_range)
        deduped.append((score, start, hit))

    candidates = deduped
    if len(deduped) > _MAX_SEARCH_HITS:
        high_confidence = [
            item for item in deduped
            if item[0][0] > 0 or item[0][2] > 0
        ]
        if not high_confidence or len(high_confidence) > _MAX_SEARCH_HITS:
            return [], len(deduped)
        candidates = high_confidence

    hits: list[EvidenceHit] = []
    selected_ranges = []
    for _, _, hit in candidates:
        a, b = hit.provenance.line_range
        if any(max(0, min(b, d)-max(a, c)+1) / max(1, min(b-a+1, d-c+1)) >= 0.6 for c, d in selected_ranges):
            continue
        selected_ranges.append((a, b))
        hits.append(hit)
        if len(hits) >= remaining:
            break
    return hits[:remaining], len(candidates)


def _ordered_corpora_for_tier(
    candidates: list[CorpusEntry], tier: Tier
) -> list[CorpusEntry]:
    """Order corpora within a tier so NCCN > EANO > ASCO/SNO > others."""
    tier_entries = by_tier(candidates, tier)
    priority = {
        "nccn_cns": 0,
        "nccn_cns_full": 1,
        "eano_esmo_bm": 2,
        "asco_sno_astro_bm": 3,
    }
    return sorted(tier_entries, key=lambda e: (priority.get(e.corpus_id, 99), e.corpus_id))


def _all_permitted_corpora(allowed_scopes: dict[str, bool] | None) -> list[CorpusEntry]:
    entries = sorted(cat.runtime_corpus().values(), key=lambda e: (e.tier != "practice", e.corpus_id))
    return [entry for entry in entries if _corpus_permitted(entry, allowed_scopes)]


def _legacy_context_corpora(tumor_context: str, allowed_scopes: dict[str, bool] | None) -> list[CorpusEntry]:
    return [
        entry for entry in cat.runtime_corpus().values() if tumor_context in entry.tumor_scope
        if _corpus_permitted(entry, allowed_scopes)
    ]


# --- Public API ------------------------------------------------------------

@_catalog_errors
def search_evidence(
    query: str,
    corpus_id: str = "",
    intent: str | None = None,
    max_results: int = 5,
    *,
    tumor_context: str | None = None,
    allowed_scopes: dict[str, bool] | None = None,
) -> str:
    """Run deterministic retrieval over one selected guideline corpus.

    Returns a JSON-encoded `SearchEvidenceResult` so the LLM gets a
    schema-stable payload regardless of how its framework serialises
    Python objects.

    Preferred LLM-facing usage is `search_evidence(query, corpus_id,
    max_results)`, where `corpus_id` comes from `list_evidence_corpora()`.
    The legacy `(query, tumor_context, intent, max_results)` shape is still
    accepted for old citation replay, but new agents should choose a concrete
    corpus instead of asking Python to infer one from tumour context.
    """
    query = str(query or "").strip()
    if isinstance(intent, int):
        max_results, intent = intent, None
    if not query:
        return SearchEvidenceResult(
            stop=_stop("empty_query", "query must not be empty or whitespace-only"),
        ).model_dump_json()

    # Backward compatibility: old callers pass
    # search_evidence(query, tumor_context, intent, max_results). In that form
    # the second positional value is a scope key, not a corpus id.
    lookup_key = str(corpus_id or "").strip()
    legacy_context = tumor_context or (lookup_key if lookup_key not in cat.runtime_corpus() else None)

    try:
        max_results_int = max(1, min(int(max_results), _MAX_SEARCH_HITS))
    except Exception:
        max_results_int = 5

    catalog = cat.runtime_corpus()
    full = [entry for entry in catalog.values() if entry.full_manifest_path and _corpus_permitted(entry, allowed_scopes)]
    if (lookup_key in catalog and catalog[lookup_key].full_manifest_path) or (not lookup_key and not tumor_context and full):
        from skills.full_pdf_evidence.scripts.runtime import search_snapshot
        selected = [entry for entry in full if not lookup_key or entry.corpus_id == lookup_key]
        if not selected:
            return SearchEvidenceResult(stop=_stop('out_of_scope','The document is outside the bound scope.')).model_dump_json()
        expanded = ' '.join(v for token in _tokenize(query) for v in _variants(token))
        response = search_snapshot(selected[0].full_manifest_path,query,lookup_key,max_results_int,expanded_query=expanded)
        visible = {entry.corpus_id:entry for entry in selected}
        full_hits = []
        for row in response['hits']:
            if row['corpus_id'] not in visible: continue
            provenance = _provenance(visible[row['corpus_id']],row['start_line'],row['end_line'])
            provenance.ranking = row['ranking']
            full_hits.append(EvidenceHit(text=row['text'],provenance=provenance))
        return SearchEvidenceResult(hits=full_hits,
            stop=None if full_hits else _stop('no_hits','No indexed passage retrieved; shorten or translate the query, inspect document pages; this is not proof of no clinical evidence.'),
            corpora_searched=list(visible),tier_searched=sorted({e.tier for e in selected}),
            retrieval_mode=response['retrieval_mode'],semantic_status=response['semantic_status'],
            context_note='Rank is retrieval relevance, not clinical support. '+('Local semantic encoder unavailable; explicit lexical fallback.' if response['semantic_status']=='unavailable' else 'Read surrounding text/table footnotes before citing.')).model_dump_json()

    if lookup_key in cat.runtime_corpus():
        entry = cat.runtime_corpus()[lookup_key]
        if not _corpus_permitted(entry, allowed_scopes):
            return SearchEvidenceResult(
                stop=_stop(
                    "out_of_scope",
                    f"corpus_id={lookup_key!r} is not in this SA's allowed scope.",
                )
            ).model_dump_json()
        candidates = [entry]
    elif legacy_context:
        candidates = _legacy_context_corpora(legacy_context, allowed_scopes)
    else:
        candidates = _all_permitted_corpora(allowed_scopes)

    if not candidates:
        result = SearchEvidenceResult(
            stop=_stop(
                "no_hits",
                f"no visible corpus matched corpus_id={lookup_key!r} or tumor_context={legacy_context!r}",
            )
        )
        return result.model_dump_json()

    hits: list[EvidenceHit] = []
    tiers_searched: list[Tier] = []
    corpora_searched: list[str] = []
    remaining = max_results_int

    # When a concrete corpus is selected, search only that source. In legacy
    # context/all-corpus mode, preserve practice-before-review ordering.
    tiers = [candidates[0].tier] if len(candidates) == 1 and lookup_key in cat.runtime_corpus() else ["practice", "review"]
    for tier in tiers:
        if hits:
            break
        ordered = _ordered_corpora_for_tier(candidates, tier)  # type: ignore[arg-type]
        if not ordered:
            continue
        tiers_searched.append(tier)  # type: ignore[arg-type]
        for entry in ordered:
            corpora_searched.append(entry.corpus_id)
            try:
                found, total_found = _scan_corpus(entry, query, remaining)
            except (OSError, ValueError):
                return SearchEvidenceResult(stop=_stop("source_hash_mismatch", "Source snapshot changed or unavailable; do not use as evidence.")).model_dump_json()
            if total_found > _MAX_SEARCH_HITS:
                return SearchEvidenceResult(
                    stop=_stop(
                        "too_many_hits",
                        (
                            f"query {query!r} matched more than {_MAX_SEARCH_HITS} "
                            f"windows in corpus_id={entry.corpus_id!r}. "
                            "Use a more specific phrase, add a drug/gene/modality/dose term, "
                            "or choose a narrower corpus."
                        ),
                    ),
                    tier_searched=tiers_searched,
                    corpora_searched=corpora_searched,
                ).model_dump_json()
            if found:
                hits.extend(found)
                remaining -= len(found)
                if remaining <= 0:
                    break

    if not hits:
        result = SearchEvidenceResult(
            stop=_stop(
                "no_hits",
                (
                    f"no passage match for {query!r} in any "
                    f"tier (searched: {tiers_searched})."
                ),
            ),
            tier_searched=tiers_searched,
            corpora_searched=corpora_searched,
        )
        return result.model_dump_json()

    return SearchEvidenceResult(
        hits=hits,
        tier_searched=tiers_searched,
        corpora_searched=corpora_searched,
    ).model_dump_json()


@_catalog_errors
def list_evidence_corpora(
    tumor_context: str = "",
    *,
    allowed_scopes: dict[str, bool] | None = None,
) -> str:
    """Return visible guideline corpus ids and paths.

    This is a deterministic discovery tool, equivalent to a scoped `ls`.
    New agents should call it without arguments, inspect titles/paths/scopes,
    then pass a concrete `corpus_id` to `search_evidence`.
    """
    if tumor_context:
        entries = _legacy_context_corpora(tumor_context, allowed_scopes)
    else:
        entries = _all_permitted_corpora(allowed_scopes)
    hits: list[EvidenceHit] = []
    for entry in entries:
        if not _corpus_permitted(entry, allowed_scopes):
            continue
        hits.append(
            EvidenceHit(
                text=f"{entry.corpus_id}\t{entry.tier}\t{entry.title or entry.path.stem}\t{entry.source_version or 'version unknown'}\t{entry.quality_status}\tPDF page: {entry.pdf_page or 'N/A'}; total pages: {entry.page_count or 'N/A'}; read with fetch_evidence_passage/read_evidence_page; flags: {','.join(entry.quality_flags)}",
                provenance=_provenance(entry, 1, 1),
            )
        )
    if not hits:
        return SearchEvidenceResult(
            stop=_stop("no_hits", f"no visible corpus matched tumor_context={tumor_context!r}")
        ).model_dump_json()
    return SearchEvidenceResult(
        hits=hits,
        tier_searched=sorted({h.provenance.tier_hit for h in hits}),
        corpora_searched=[h.provenance.corpus_id for h in hits],
    ).model_dump_json()


@_catalog_errors
def fetch_evidence_passage(
    corpus_id: str,
    start_line: int,
    end_line: int,
    *,
    allowed_scopes: dict[str, bool] | None = None,
) -> str:
    """Fetch a physical line range from a catalogued guideline corpus.

    This is the audit-friendly counterpart to `sed -n '<start>,<end>p'`.
    It accepts flat scalar arguments to avoid shell/JSON escaping issues.
    """
    entry = cat.runtime_corpus().get(corpus_id)
    if entry is None:
        return SearchEvidenceResult(
            stop=_stop("no_hits", f"unknown corpus_id={corpus_id!r}")
        ).model_dump_json()
    if not _corpus_permitted(entry, allowed_scopes):
        return SearchEvidenceResult(
            stop=_stop(
                "out_of_scope",
                f"corpus_id={corpus_id!r} is not in this SA's allowed scope.",
            )
        ).model_dump_json()

    try:
        text = _read_source(entry)
    except (OSError, ValueError):
        return SearchEvidenceResult(stop=_stop("source_hash_mismatch", "Source snapshot changed or unavailable.")).model_dump_json()
    lines = text.splitlines()
    start = max(1, int(start_line))
    end = min(len(lines), int(end_line))
    if start > end:
        return SearchEvidenceResult(
            stop=_stop("empty_query", f"invalid line range: {start_line}-{end_line}")
        ).model_dump_json()
    truncated = end - start + 1 > _MAX_FETCH_LINES
    if truncated:
        end = start + _MAX_FETCH_LINES - 1

    return SearchEvidenceResult(
        truncated=truncated,
        continuation_start_line=end + 1 if truncated else None,
        context_note="Continue fetching to include table footnotes/context" if truncated else None,
        hits=[
            EvidenceHit(
                text="\n".join(lines[start - 1 : end]),
                provenance=_provenance(entry, start, end),
            )
        ],
        tier_searched=[entry.tier],
        corpora_searched=[entry.corpus_id],
    ).model_dump_json()


def make_search_evidence_tool(
    allowed_scopes: dict[str, bool],
    sa_name: str = "anonymous",
) -> Callable[..., str]:
    """Bind per-SA scope and return a tool with the public signature.

    The returned callable has the exact LLM-facing signature documented
    in `tools.md` — `allowed_scopes` is closed-over and never exposed
    to the model.
    """
    # Frozen audit snapshot. Not used at the hot path; kept for the
    # auditor to verify scope at call time.
    binding = ScopeBinding(
        sa_name=sa_name,
        scope=ScopeSpec(allowed=dict(allowed_scopes)),
        created_at_iso=_dt.datetime.now(_dt.timezone.utc).isoformat(),
    )
    bound_scopes = dict(allowed_scopes)

    def _bound(
        query: str,
        corpus_id: str,
        max_results: int = 5,
    ) -> str:
        return search_evidence(
            query=query,
            corpus_id=corpus_id,
            max_results=max_results,
            allowed_scopes=bound_scopes,
        )

    _bound.__name__ = "search_evidence"
    _bound.__doc__ = search_evidence.__doc__
    _bound.scope_binding = binding  # type: ignore[attr-defined]
    return _bound


def make_list_evidence_corpora_tool(
    allowed_scopes: dict[str, bool],
    sa_name: str = "anonymous",
) -> Callable[..., str]:
    binding = ScopeBinding(
        sa_name=sa_name,
        scope=ScopeSpec(allowed=dict(allowed_scopes)),
        created_at_iso=_dt.datetime.now(_dt.timezone.utc).isoformat(),
    )
    bound_scopes = dict(allowed_scopes)

    def _bound() -> str:
        return list_evidence_corpora(
            allowed_scopes=bound_scopes,
        )

    _bound.__name__ = "list_evidence_corpora"
    _bound.__doc__ = list_evidence_corpora.__doc__
    _bound.scope_binding = binding  # type: ignore[attr-defined]
    return _bound


def make_fetch_evidence_passage_tool(
    allowed_scopes: dict[str, bool],
    sa_name: str = "anonymous",
) -> Callable[..., str]:
    binding = ScopeBinding(
        sa_name=sa_name,
        scope=ScopeSpec(allowed=dict(allowed_scopes)),
        created_at_iso=_dt.datetime.now(_dt.timezone.utc).isoformat(),
    )
    bound_scopes = dict(allowed_scopes)

    def _bound(corpus_id: str, start_line: int, end_line: int) -> str:
        return fetch_evidence_passage(
            corpus_id=corpus_id,
            start_line=start_line,
            end_line=end_line,
            allowed_scopes=bound_scopes,
        )

    _bound.__name__ = "fetch_evidence_passage"
    _bound.__doc__ = fetch_evidence_passage.__doc__
    _bound.scope_binding = binding  # type: ignore[attr-defined]
    return _bound
