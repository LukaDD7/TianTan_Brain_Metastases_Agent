"""Aggregated read-window snapshot for fully-read label sections.

The binding gate requires a label section to be read end-to-end before a
claim can cite it, but the claim's `source_core_summary` carried only the
one 6000-char window the SA named as its evidence handle. The section's
remaining windows were read (coverage passed), yet the claim's audited
snapshot was blind to them: per-claim auditors saw "claim mentions details
that are not in the summary" and judged semantic_support_status=partial
even though the run physically read the supporting text. This module joins
all covered windows of the SAME (parent_receipt_id, source_selector) into
one contiguous snapshot so the summary reflects what the run actually read.
"""
from .handoff import body_of, selected_source

# A joined snapshot stays bounded at the binding gate's own completeness limit
# (binding._SECTION_READ_COMPLETE_LIMIT): this is an audit projection of a
# section the run already read completely. Sections above the limit keep
# windowed citations by design, so they never reach this aggregation path with
# full coverage. Imported lazily inside the function to avoid the circular
# import (binding imports this module at module load).


def _aggregate_char_limit():
    from .binding import _SECTION_READ_COMPLETE_LIMIT
    return _SECTION_READ_COMPLETE_LIMIT


def aggregated_section_text(rows, read_row, parent_row, selector):
    """Return the joined read text for a fully-covered label-section citation.

    Only reads of the same parent receipt and source selector count, and only
    a contiguous [0, section length) coverage (already enforced by
    ``binding._section_read_incomplete``) is joined. Returns ``None`` when the
    reads do not form such a coverage — callers then keep the single-window
    snapshot rather than manufacturing a partial aggregate.
    """
    parent_body = body_of(parent_row)
    read = body_of(read_row)
    if not (read.get('source_selector', '') or selector or '').startswith('section:'):
        return None
    try:
        source = selected_source(parent_row, selector)
    except ValueError:
        return None
    text = source.get('text')
    if not isinstance(text, str) or not text or len(text) > _aggregate_char_limit():
        return None
    parent_id = parent_row.get('receipt_id')
    effective_selector = read.get('source_selector') or selector
    windows = []
    for row in rows:
        if row.get('tool_name') != 'fetch_evidence_receipt':
            continue
        body = body_of(row)
        if body.get('parent_receipt_id') != parent_id or body.get('source_selector') != effective_selector:
            continue
        offset = body.get('offset')
        window_text = body.get('text')
        if isinstance(offset, int) and isinstance(window_text, str):
            # Deduplicate repeated reads of the same window: a re-executed
            # identical read (e.g. the binding recovery instruction's re-read
            # from offset 0, or a verification re-read) records a second
            # receipt row at the same offset. Coverage is a set of intervals,
            # not a sequence of receipts, so only the first window at each
            # offset participates in the join.
            if any(existing_offset == offset for existing_offset, _ in windows):
                continue
            windows.append((offset, window_text))
    if not windows:
        return None
    windows.sort(key=lambda pair: pair[0])
    joined = []
    expected = 0
    for offset, window_text in windows:
        # The run's reader paginates without gaps; only a contiguous chain
        # from offset 0 that reaches the section end can be joined.
        if offset != expected:
            return None
        joined.append(window_text)
        expected = offset + len(window_text)
    aggregate = ''.join(joined)
    if expected < len(text) or len(aggregate) != len(text):
        return None
    return aggregate
