---
name: pdf-inspector
description: "Read-only PDF evidence inspection for the imaging specialist. Uses registered document page text and physical page images; never requires shell execution or file writes."
allowed_tools: ["list_evidence_corpora", "search_evidence", "fetch_evidence_passage", "read_evidence_page", "view_evidence_page", "read_file", "ls", "glob", "grep"]
---

# Scoped PDF inspection

Use this protocol when an imaging finding must come from a local PDF rather than the supplied patient text.

1. Call `list_evidence_corpora` and identify the registered document by its returned `corpus_id`. Do not guess a corpus ID or use a filesystem path as one.
2. Locate relevant text with `search_evidence`, then read the physical page with `read_evidence_page(corpus_id, pdf_page)`. Use `fetch_evidence_passage` for the disclosed line range when the page text continues.
3. For an unclear text layer, table, footnote, or contradictory OCR, call `view_evidence_page(corpus_id, pdf_page)` for that same page. Record visual verification only when an actual page image was returned and inspected.
4. `read_file`, `ls`, `glob`, and `grep` may inspect disclosed run-local text/Markdown files. They do not parse arbitrary PDF binaries.
5. There is no `execute`, `analyze_image`, PDF-rendering shell command, or write operation in this specialist scope. Do not attempt to reconstruct the legacy MinerU/KG workflow.
6. If a patient PDF is not a registered evidence corpus and no readable text extraction is supplied, disclose that its PDF content could not be inspected. Do not claim text extraction, OCR, page rendering, or visual verification that was not executed.

Cite only values supported by the exact returned page/passage and preserve `corpus_id`, physical page, line range, and extraction quality flags. A failed or unavailable visual check lowers confidence; it does not justify guessing a measurement.
