---
name: pdf-inspector
description: "Deterministic PDF content extraction and visual verification tool for clinical guidelines (NCCN, ESMO, ASCO) and neuroradiology imaging reports. MUST be called when any parameter (dose, decision criteria, holding window, imaging finding) needs to come from a local PDF — values must never be recalled from training data when a source PDF exists."
allowed_tools: ["execute", "analyze_image"]
---

## Deterministic Query Tool — NOT Latent Reasoning

This skill extracts content from local PDF files using three tracks: text extraction (MinerU), page rendering (PyMuPDF), and VLM visual analysis. Results are authoritative for their source document.
You MUST call this skill rather than recalling values from training data whenever the answer should come from a specific local PDF (e.g., a guideline file in `/workspace/sandbox/Guidelines/` or a patient imaging report).

---

## MUST CALL WHEN

- A clinical parameter (dose range, treatment algorithm step, eligibility criterion) needs to be cited from an NCCN, ESMO, or ASCO guideline.
- A neuroradiology imaging report needs structured parameter extraction (lesion count, max diameter, mass effect, midline shift).
- A markdown extraction appears garbled (e.g., "1524 gY" instead of "15-24 Gy") and visual verification is required.
- Any dose value, safety threshold, holding window, or decision-tree branch is being cited — dual-track verification is mandatory for these (see below).

---

## MUST NOT infer from training data

- Radiation dose values (SRS Gy ranges, WBRT doses, fractionation schemes) — extract from the guideline PDF.
- Treatment algorithm branch conditions — read the actual flowchart.
- Any numerical parameter that appears in the source PDF — do not recall, extract.
- Page or section numbers — locate via grep or raw JSON search, not from memory.

---

## Query Protocol

### Step 0: Check Cache Before Parsing (MANDATORY)

MinerU parsing is slow. Before running any parse script, check if the output markdown already exists:
- Target: `/workspace/sandbox/<PDF_BASENAME>_output/<PDF_BASENAME>.md`
- If EXISTS: use `read_file` on the existing markdown. Do NOT re-run MinerU.
- If NOT EXISTS: proceed to Track 1.

Also check the Knowledge Graph cache before calling VLM (see Step 2.5 below).

---

### Track 1: Global Text Extraction (MinerU)

Converts the full PDF to structured Markdown. Use for initial content search.

```bash
conda run -n mineru_env python \
    /skills/pdf-inspector/scripts/parse_pdf_to_md.py \
    /workspace/sandbox/Guidelines/{PDF_FILENAME}.pdf \
    -o /workspace/sandbox/
```

Search the output markdown:
```bash
grep -n -A 5 "{KEYWORD}" /workspace/sandbox/Guidelines/{GUIDE}_output/{GUIDE}.md
```

Common NCCN chapter markers: `brain-c` (Radiation Therapy), `ltd-1` (Limited Metastases), `brain-mets-a` (Systemic Therapy).

---

### Track 2: Page Rendering (Visual Probe)

Renders a specific PDF page to JPEG when the extracted text is unclear or you need visual context.

```bash
conda run -n mineru_env python \
    /skills/pdf-inspector/scripts/render_pdf_page.py \
    /workspace/sandbox/Guidelines/{PDF_FILENAME}.pdf \
    --pages {PAGE_NUMBER}
```

**Finding the page number:**
1. Look for the nearest `<!-- Page X -->` comment in the Markdown.
2. If only a hash filename is available, read `_image_page_map.json`.
3. Search `parsed_data_raw.json` with a Python snippet to find the keyword and page number.

Output: `/workspace/sandbox/{PDF_BASENAME}_page_{PAGE}.jpg`

---

### Track 3: VLM Visual Analysis

Use to analyze rendered JPEG pages when text extraction is insufficient. Requires Track 2 first.

Activate VLM when:
- Markdown text is fragmented, garbled, or OCR-corrupted.
- The target content is a complex decision flowchart, merged-cell table, or diagram.

```python
analyze_image(
    image_path="/workspace/sandbox/pdf_images_{BASENAME}_{TIMESTAMP}/page_{XXXX}.jpg",
    query="{SPECIFIC_EXTRACTION_QUERY}"
)
```

**Query templates:**
- Dose tables: `"Extract all radiation therapy dose information: dose ranges in Gy, number of fractions, tumor size conditions, qualifying criteria. Format as structured data."`
- Decision flowcharts: `"Analyze this NCCN decision flowchart. Trace the decision path for [condition]. Identify branch conditions, recommended treatments, and footnote references including all superscript letters and their footnote text."`
- Garbled content: `"This page had OCR errors. Extract correct values for: [specific parameter]. Include units."`

**Footnote handling:** When superscript letters appear on clinical terms (e.g., Surgery^c), always separate the base term from the superscript and cross-reference the footnote at the bottom of the page.

**VLM call limit:** Do not exceed 3 `analyze_image` calls per agent task.

---

### Step 2.5: Knowledge Graph Cache (MANDATORY Before VLM)

Before calling VLM, query the KG cache. If the KG has a hit, skip VLM.

```bash
# Dose query
conda run -n tiantanBM_agent python /skills/pdf-inspector/scripts/kg_query.py \
    --query dose --modality {SRS|WBRT|SRT} --size-condition "{e.g., ≤2cm}"

# Decision path query
conda run -n tiantanBM_agent python /skills/pdf-inspector/scripts/kg_query.py \
    --query decision --feature "{feature}" --operator "{op}" --value "{val}"

# Full-text search
conda run -n tiantanBM_agent python /skills/pdf-inspector/scripts/kg_query.py \
    --query search --text "{search term}"
```

| KG Result | Action |
|---|---|
| Hit (exit code 0) | Use KG result directly. Cite as `[KG Cache: confidence=X]`. Skip VLM. |
| Miss (exit code 1) | Proceed to VLM (Track 3). |

After VLM completes, write results back to KG:
```bash
conda run -n tiantanBM_agent python /skills/pdf-inspector/scripts/kg_query.py \
    --store \
    --vlm-response "{VLM_OUTPUT}" \
    --pdf-name "{FILE}.pdf" \
    --page {PAGE_NUMBER} \
    --section "{SECTION_ID}" \
    --query-context "{ORIGINAL_QUERY}"
```

---

## Dual-Track Mandatory Verification

For any of the following content categories, you MUST verify using BOTH Track 1 (text) AND Track 3 (VLM) before writing values into the report:

| Category | Trigger Terms |
|---|---|
| Dose values | `Gy`, `cGy`, `mg`, `mg/m²`, `AUC`, `fraction` |
| Radiation parameters | `SRS`, `SRT`, `WBRT`, `dose`, `fractionation` |
| Safety thresholds | `contraindication`, `hold`, `resume`, `washout`, `stopping` |
| Numeric criteria | `≤`, `≥`, `<`, `>`, `threshold`, `cutoff` |
| Time windows | `days before surgery`, `days after surgery`, `weeks` |
| Decision branches | `decision tree`, `pathway`, `flowchart`, `criteria` |

After both tracks complete, compare results:

| Comparison | Citation |
|---|---|
| Text = Visual (match) | `[Local: {FILE}.pdf, Page {N}, Dual-Track Verified]` |
| Text != Visual (conflict) | Use visual value; note discrepancy; cite `[Dual-Track: Visual Override]` |
| Visual unreadable | Use text value; flag `[Dual-Track: Visual Unreadable, Text Only]`; reduce confidence |

**A dose or safety threshold value that has not been dual-track verified must not be written into the final report.**

---

## Neuroradiology Imaging Extraction

When extracting parameters from a patient imaging report PDF:

Required fields to extract:
- `max_diameter_cm`: Largest lesion diameter.
- `lesion_count`: Total number of brain metastases.
- `midline_shift`: Presence and degree (mm if stated).
- `mass_effect_level`: none / mild / moderate / severe.
- `hydrocephalus`: true / false.
- `is_eloquent_area`: true / false (based on location description).
- `edema_index`: Ratio or descriptive index.
- `hemorrhage_present`: true / false.

These values feed the KDP voting logic (local therapy modality, surgery indication, treatment urgency) and must be extracted from the document, not estimated.

---

## Output Format

| Track | Citation Format |
|---|---|
| Track 1 (Markdown text) | `[Local: {FILENAME}.md, Section: {HEADER}]` or `[Local: {FILENAME}.md, Line {N}]` |
| Track 2 + 3 (Visual) | `[Local: {FILENAME}.pdf, Page {N}, Visual Probe]` |
| Dual-Track verified | `[Local: {FILENAME}.pdf, Page {N}, Dual-Track Verified]` |
| KG cache hit | `[KG Cache: confidence={X}]` |

**Prohibited citation format:** `[Local: {FILENAME}, Page X]` without explicit Visual Probe or Dual-Track verification for any dose, threshold, or time-window value.

---

## Error Handling

- If a referenced image in Markdown is corrupted: fall back to Track 2 immediately.
- If VLM analysis is inconclusive: state "Visual analysis inconclusive — expert review recommended." Do not guess.
- Never use `--input` flag for Track 1 — the PDF path is a positional argument.
- Always use `conda run -n mineru_env` for PDF scripts.
- Always use `/workspace/sandbox/` paths (mapped to SANDBOX_DIR), never absolute host paths.
