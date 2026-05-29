# Latent / Deterministic Boundary: imaging_sa

| Sub-step | Latent (LLM) | Deterministic (Python/Tool) | Justification |
|---|---|---|---|
| Locate imaging section in patient record | Yes — semantic understanding of free-form Chinese/English radiology text | No | Report language is unstructured; the LLM must identify which paragraph describes the head MRI / enhanced MRI / cranial CT |
| Identify which PDF pages contain measurements | Yes — LLM infers from report structure and section headings which pages are relevant | No | Page relevance is a semantic inference about document layout, not a fixed rule |
| Extract exact numeric values from PDF | No — LLM must NOT infer these from memory or qualitative language | Yes — `pdf-inspector` tool call (text extraction mode first, VLM rendering only as fallback) | Exact numbers (diameter mm, shift mm) must originate from the source document, not from LLM recall. A number stated by the LLM without a tool-confirmed source is clinically unacceptable |
| Extract exact numeric values from text report | Yes — LLM reads clearly and explicitly stated numbers from `patient_text` | No | When a number such as "最大径3.5cm" is unambiguously printed in the text field, LLM reading is sufficient; no tool overhead is needed |
| Ambiguous or contradictory measurements → VLM | No — LLM must not guess when text is contradictory | Yes — `pdf-inspector` VLM call (capped at 3 `analyze_image` sub-calls); triggered only when text extraction is insufficient or values conflict across sections | VLM visual confirmation is reserved strictly for conflict resolution; using it by default inflates tool budget and delays output |
| Unit conversion (mm → cm) | No — LLM must NOT perform arithmetic | Yes — Python: `value_cm = extracted_mm / 10`. This calculation is applied by the deterministic validation layer before populating `max_diameter_cm` | Arithmetic, no matter how trivial, must be deterministic. LLM rounding errors on unit conversion have caused downstream threshold misclassification in prior versions |
| `mass_effect_level` classification (none / mild / moderate / severe) | Yes — clinical judgment integrating midline shift magnitude, edema extent, herniation risk, and reported symptoms | No | Grading requires contextual reasoning about multiple factors simultaneously; no scalar formula reproduces this reliably for all cases |
| `hydrocephalus` detection | Yes — semantic reading of free-text descriptions ("脑积水", "室管膜扩张", "脑室增大") | No | Binary presence/absence from unstructured text; LLM handles abbreviations and synonyms that a regex cannot |
| `midline_shift` boolean | Yes — semantic parsing of phrases like "中线结构居中" (false) vs "中线左偏5mm" (true) | No (boolean result), but the numeric shift magnitude that informs this judgment must have been extracted by pdf-inspector or read verbatim from `patient_text` | The boolean is a semantic interpretation of a numeric fact; the numeric fact itself must be tool-sourced |
| `is_eloquent_area` classification | Yes — anatomical reasoning about whether lesion location overlaps with motor cortex, language cortex, visual cortex, or internal capsule | No | Requires spatial clinical reasoning about location descriptors; not reducible to keyword matching |
| KDP votes | Yes — clinical judgment grounded in deterministically extracted geometric facts from Steps 2–3 | Schema validation (Pydantic) enforces valid `kdp_id` values and type correctness | Votes are latent reasoning FROM deterministic data; the LLM must not cast a vote before the numeric parameters are tool-confirmed |
| `decision_confidence` (0.0–1.0) | Yes — self-assessment of overall extraction quality: PDF quality, text clarity, presence of contradictions | No | Confidence is a meta-judgment about the extraction process; no formula computes this |
| Tool call count enforcement (max 25) | No | Yes — DeepAgent harness tracks call count and forces termination at limit | Loop counting is deterministic; the LLM does not track this itself |
| Output JSON schema validation | No | Yes — Pydantic `ImagingOutput` validates field types, required fields, `max_diameter_cm > 0`, `edema_index >= 0`, `0.0 <= decision_confidence <= 1.0` | Structural and range validation is 100% deterministic |
| Routing (which agent runs next) | No | Yes — `triage_resolver.py` and `dispatch_stage_1()` in orchestrator | Routing is always deterministic Python; the imaging SA never decides who runs next |

## Boundary Rules Summary

1. **Exact numeric values must be tool-sourced or verbatim-text-read.** If `patient_text` contains an explicit measurement, the LLM may read it directly. If the measurement is only available in a PDF, `pdf-inspector` must be called before the value is cited.

2. **Arithmetic is deterministic.** The LLM must never compute `mm / 10`. The conversion happens in the deterministic validation layer using the raw extracted value.

3. **VLM (analyze_image) is a conflict-resolution tool, not a default.** It is triggered only when text extraction returns contradictory values across sections of the same report.

4. **KDP votes are downstream of data extraction.** A vote must not be cast until `max_diameter_cm`, `lesion_count`, and `midline_shift` have been extracted (via text or pdf-inspector).

5. **Treatment recommendations are forbidden.** The imaging SA describes what is seen; it does not interpret what should be done beyond KDP votes within the schema's constrained option sets.
