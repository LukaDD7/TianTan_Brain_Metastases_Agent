# Scalar tools

list_run_receipts(tool_name: str='', drug_name: str='', status: str='', max_results: int=20) lists actual permitted run results, not clinical recommendations.
fetch_evidence_receipt(receipt_id: str, offset: int=0, max_chars: int=12000, section: str='') accepts an exact execution-owned short handle/full ID. Hit/section handles select their actual stored source. No host paths or JSON params. Agent reads start at offset 0; identical normalized windows reuse the executed result. Continue only with the disclosed `next_read` (`continuation_handle` + `continuation_offset`). Arbitrary overlapping/skipped windows return `non_contiguous_receipt_read` with the correct `next_read`; changing `max_chars` is not a workaround. The model-visible evidence workset retains actual read handles for citations, so citation assembly does not require another read. The raw replay API remains unchanged.

Bound evidence tools return a bounded envelope for large bodies and labels; small hits retain original fields plus handles. Full content remains in the receipt. Empty, failed or metadata-only results cannot fulfil evidence obligations.
