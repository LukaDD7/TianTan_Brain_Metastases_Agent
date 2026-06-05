"""Deterministic evidence retrieval over the corpus catalog.

LLM-facing functions:
- `search_evidence`: passage-window retrieval over local guideline text.
- `list_evidence_corpora`: discover in-scope guideline corpus ids.
- `fetch_evidence_passage`: re-open a physical line range by corpus id.

Factories close over per-SA scope at registration time.
"""
from __future__ import annotations

import datetime as _dt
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


def _tokenize(query: str) -> list[str]:
    """Lowercase + split on non-alphanumeric, drop stopwords + 1-char tokens.

    Natural-language input like "SRS dose Gy fraction brain metastases"
    yields ['srs', 'dose', 'gy', 'fraction', 'brain', 'metastases']."""
    import re
    raw = re.split(r"[^a-zA-Z0-9]+", query.lower())
    return [t for t in raw if t and len(t) > 1 and t not in _STOPWORDS]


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
    matched = sum(1 for tok in tokens if tok in window_lc)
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
    text = entry.path.read_text(encoding="utf-8", errors="replace")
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
                        provenance=Provenance(
                            corpus_id=entry.corpus_id,
                            path=str(entry.path),
                            line_range=(start, end),
                            tier_hit=entry.tier,
                        ),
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
    for _, _, hit in candidates:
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
    entries = sorted(cat.CORPUS.values(), key=lambda e: (e.tier != "practice", e.corpus_id))
    return [entry for entry in entries if _corpus_permitted(entry, allowed_scopes)]


def _legacy_context_corpora(tumor_context: str, allowed_scopes: dict[str, bool] | None) -> list[CorpusEntry]:
    return [
        entry for entry in by_scope(tumor_context)
        if _corpus_permitted(entry, allowed_scopes)
    ]


# --- Public API ------------------------------------------------------------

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
    if not query:
        return SearchEvidenceResult(
            stop=_stop("empty_query", "query must not be empty or whitespace-only"),
        ).model_dump_json()

    # Backward compatibility: old callers pass
    # search_evidence(query, tumor_context, intent, max_results). In that form
    # the second positional value is a scope key, not a corpus id.
    lookup_key = str(corpus_id or "").strip()
    legacy_context = tumor_context or (lookup_key if lookup_key not in cat.CORPUS else None)

    try:
        max_results_int = max(1, min(int(max_results), _MAX_SEARCH_HITS))
    except Exception:
        max_results_int = 5

    if lookup_key in cat.CORPUS:
        entry = cat.CORPUS[lookup_key]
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
    tiers = [candidates[0].tier] if len(candidates) == 1 and lookup_key in cat.CORPUS else ["practice", "review"]
    for tier in tiers:
        if hits:
            break
        ordered = _ordered_corpora_for_tier(candidates, tier)  # type: ignore[arg-type]
        if not ordered:
            continue
        tiers_searched.append(tier)  # type: ignore[arg-type]
        for entry in ordered:
            corpora_searched.append(entry.corpus_id)
            found, total_found = _scan_corpus(entry, query, remaining)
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
                text=f"{entry.corpus_id}\t{entry.tier}\t{entry.path}",
                provenance=Provenance(
                    corpus_id=entry.corpus_id,
                    path=str(entry.path),
                    line_range=(1, 1),
                    tier_hit=entry.tier,
                ),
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
    entry = cat.CORPUS.get(corpus_id)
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

    text = entry.path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    start = max(1, int(start_line))
    end = min(len(lines), int(end_line))
    if start > end:
        return SearchEvidenceResult(
            stop=_stop("empty_query", f"invalid line range: {start_line}-{end_line}")
        ).model_dump_json()
    if end - start + 1 > _MAX_FETCH_LINES:
        end = start + _MAX_FETCH_LINES - 1

    return SearchEvidenceResult(
        hits=[
            EvidenceHit(
                text="\n".join(lines[start - 1 : end]),
                provenance=Provenance(
                    corpus_id=entry.corpus_id,
                    path=str(entry.path),
                    line_range=(start, end),
                    tier_hit=entry.tier,
                ),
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
