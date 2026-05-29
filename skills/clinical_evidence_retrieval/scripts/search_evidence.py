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
from .corpus_catalog import CORPUS, CorpusEntry, by_scope, by_tier

# Window of lines emitted around each hit (1-indexed inclusive).
_WINDOW_BEFORE = 2
_WINDOW_AFTER = 4
_MAX_FETCH_LINES = 80


# --- Helpers ---------------------------------------------------------------

def _stop(reason: str, message: str, route_to: str | None = None) -> StopSignal:
    return StopSignal(reason=reason, message=message, route_to=route_to)


def _intent_routes_out(intent: str) -> StopSignal | None:
    if intent in {"pk_data", "trial_efficacy"}:
        return _stop(
            "route_to_pubmed",
            (
                f"intent={intent!r} is not answerable from local guidelines. "
                "Use pubmed_search_skill for primary-literature efficacy / PK data."
            ),
            route_to="pubmed_search_skill",
        )
    if intent == "gene_variant":
        return _stop(
            "route_to_oncokb",
            (
                "intent='gene_variant' is not answerable from local guidelines. "
                "Use oncokb_query_skill for actionable variant annotations."
            ),
            route_to="oncokb_query_skill",
        )
    return None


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


def _scan_corpus(entry: CorpusEntry, needle: str, remaining: int) -> list[EvidenceHit]:
    """Case-insensitive passage-window scan of a single .md file.

    Deterministic: tokenize the query, score fixed line windows, and return
    windows with explicit physical provenance. This preserves grep-like
    discoverability without exposing shell commands to the model.
    """
    if remaining <= 0:
        return []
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
    hits: list[EvidenceHit] = []
    seen_ranges: set[tuple[int, int]] = set()
    for _, _, hit in scored:
        line_range = tuple(hit.provenance.line_range)
        if line_range in seen_ranges:
            continue
        seen_ranges.add(line_range)
        hits.append(hit)
        if len(hits) >= remaining:
            break
    return hits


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


# --- Public API ------------------------------------------------------------

def search_evidence(
    query: str,
    tumor_context: str,
    intent: str,
    max_results: int = 5,
    *,
    allowed_scopes: dict[str, bool] | None = None,
) -> str:
    """Run a single deterministic guideline retrieval.

    Returns a JSON-encoded `SearchEvidenceResult` so the LLM gets a
    schema-stable payload regardless of how its framework serialises
    Python objects.

    `allowed_scopes` is normally injected by `make_search_evidence_tool`;
    when called directly (e.g. from tests) leaving it `None` means
    "no scope filter" (all eight tumour_context values permitted).
    """
    # Input validation via pydantic — also catches empty queries.
    try:
        parsed = SearchEvidenceInput(
            query=query,
            tumor_context=tumor_context,
            intent=intent,
            max_results=max_results,
        )
    except Exception as exc:  # noqa: BLE001 — surface validation cleanly
        result = SearchEvidenceResult(
            stop=_stop("empty_query", f"input rejected: {exc}"),
        )
        return result.model_dump_json()

    # 1. Intent → out-of-corpus routing.
    routed = _intent_routes_out(parsed.intent)
    if routed is not None:
        return SearchEvidenceResult(stop=routed).model_dump_json()

    # 2. Scope filter (per-SA).
    if allowed_scopes is not None and not allowed_scopes.get(parsed.tumor_context, False):
        result = SearchEvidenceResult(
            stop=_stop(
                "out_of_scope",
                (
                    f"tumor_context={parsed.tumor_context!r} is not in this SA's "
                    f"allowed scope. Use a SA registered for this tumour or escalate."
                ),
            )
        )
        return result.model_dump_json()

    # 3. Candidate corpora by tumour scope.
    candidates = by_scope(parsed.tumor_context)
    if not candidates:
        result = SearchEvidenceResult(
            stop=_stop(
                "no_hits",
                f"no corpus tagged for tumor_context={parsed.tumor_context!r}",
            )
        )
        return result.model_dump_json()

    # 4. Tier order: practice first, review only as fallback.
    hits: list[EvidenceHit] = []
    tiers_searched: list[Tier] = []
    corpora_searched: list[str] = []
    remaining = parsed.max_results

    for tier in ("practice", "review"):
        if hits:
            break
        ordered = _ordered_corpora_for_tier(candidates, tier)  # type: ignore[arg-type]
        if not ordered:
            continue
        tiers_searched.append(tier)  # type: ignore[arg-type]
        for entry in ordered:
            corpora_searched.append(entry.corpus_id)
            found = _scan_corpus(entry, parsed.query, remaining)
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
                    f"no passage match for {parsed.query!r} in any "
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
    tumor_context: str,
    *,
    allowed_scopes: dict[str, bool] | None = None,
) -> str:
    """Return in-scope corpus ids and paths for a tumor context.

    This is a deterministic discovery tool, equivalent to a scoped `ls`.
    """
    if allowed_scopes is not None and not allowed_scopes.get(tumor_context, False):
        return SearchEvidenceResult(
            stop=_stop(
                "out_of_scope",
                f"tumor_context={tumor_context!r} is not in this SA's allowed scope.",
            )
        ).model_dump_json()
    entries = by_scope(tumor_context)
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
            stop=_stop("no_hits", f"no corpus tagged for tumor_context={tumor_context!r}")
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
        tumor_context: str,
        intent: str,
        max_results: int = 5,
    ) -> str:
        return search_evidence(
            query=query,
            tumor_context=tumor_context,
            intent=intent,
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

    def _bound(tumor_context: str) -> str:
        return list_evidence_corpora(
            tumor_context=tumor_context,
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
