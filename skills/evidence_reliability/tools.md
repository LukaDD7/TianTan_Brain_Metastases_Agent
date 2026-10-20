# Scalar tools

list_run_receipts(tool_name: str='', drug_name: str='', status: str='', max_results: int=20) lists actual permitted run results, not clinical recommendations.
fetch_evidence_receipt(receipt_id: str, offset: int=0, max_chars: int=12000, section: str='') accepts an exact execution-owned short handle/full ID. Hit/section handles select their actual stored source. No host paths or JSON params.

Bound evidence tools return a bounded envelope for large bodies and labels; small hits retain original fields plus handles. Full content remains in the receipt. Empty, failed or metadata-only results cannot fulfil evidence obligations.
