# Tool / API Surface: imaging_sa

LLM-facing tools must use SCALAR arguments only.

The imaging SA is permitted exactly one tool, sourced from
`skills/_agent_sources/imaging/pdf-inspector/`.  All other tool directories
are outside the SA's skill lane and must not be invoked.

## Allowed Tools

| Tool | Status | Signature / Usage | Purpose |
|---|---|---|---|
| `pdf-inspector` | **MANDATORY** when a PDF path is available and exact numeric values (diameter, shift mm) have not been verbatim-confirmed from `patient_text` | `pdf_inspector(pdf_path: str, page_hint: str = "") -> str` — pass the absolute PDF path; optionally hint which pages to render (e.g. `"1-3"`). Returns extracted text and/or VLM-analysed content. | Extract geometric parameters (diameter mm, lesion count, midline shift mm) from MRI/CT report PDFs. Use text extraction first; invoke VLM rendering (`analyze_image`) only when the text layer is absent, unreadable, or values conflict across sections. |

## Usage Rules

1. **MANDATORY for unconfirmed PDF values**: If the PDF path is provided and any of `max_diameter_cm`, `lesion_count`, or `midline_shift` has not been confirmed verbatim from `patient_text`, `pdf-inspector` MUST be called before those values are cited. Skipping this step when a PDF is available is a protocol violation.

2. **Text-first within pdf-inspector**: Always request text extraction first. Only escalate to VLM rendering when the text layer returns no measurement or when two text sections contain contradictory values.

3. **VLM sub-calls are FALLBACK only**: `analyze_image` within `pdf-inspector` is capped at **3 calls** per SA invocation. It must not be used as the default extraction path — only as conflict-resolution for ambiguous or contradictory OCR output.

4. **Call budget**: Maximum **25 total tool calls** per SA invocation. `pdf-inspector` counts toward this budget.

5. **Page scope**: Render only the specific pages containing key imaging parameters (typically pages 1–3 of a standard MRI report). Do not render the entire PDF.

6. **Stop-on-complete**: Once `max_diameter_cm`, `lesion_count`, and `midline_shift` are all confirmed (from text or tool), stop calling tools immediately and proceed to Step 4 (latent judgment) then output the ImagingOutput JSON.

7. **Citation required**: Every numeric value sourced via `pdf-inspector` must be recorded in `imaging_citations` with `verification_method: "local_grep"` (text extraction) or `verification_method: "vlm_dual_track"` (VLM rendering), and `verification_evidence` quoting the exact extracted text and page.

## Out-of-Scope Tools (FORBIDDEN for imaging SA)

The following tool categories are explicitly outside the imaging SA's skill lane.
Invoking them constitutes a lane violation (see `boundary.md`):

| Tool | Reason |
|---|---|
| `pubmed-search` / `oncokb-lookup` | Literature and molecular databases — owned by primary-oncology and molecular-pathology SAs |
| `execute` / shell tools | No code execution allowed; arithmetic (mm → cm) is handled by the deterministic validation layer, not by shell commands |
| `cns_drug_db_skill` | CNS penetrance lookup — belongs to primary-oncology SA lane |
| Any tool not listed in `skills/_agent_sources/imaging/` | Out of lane |
