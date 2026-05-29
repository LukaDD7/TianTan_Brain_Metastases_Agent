# Latent / Deterministic Boundary: primary_oncology_sa

The core principle: the LLM interprets clinical context and synthesises therapy recommendations
only AFTER all factual data (evidence levels, CNS penetrance, NCCN framework) has been gathered
via deterministic tool calls. Evidence levels and CNS penetrance rates must NEVER be stated from
LLM training data — they are clinically actionable values whose staleness or hallucination can
lead to incorrect drug selection.

| Sub-step | Latent (LLM) | Deterministic (Python/Tool) | Justification |
|---|---|---|---|
| **Identify primary tumor type** | Yes — reads clinical narrative, pathology text, and synonyms to classify tumor type | No | Free-text mapping; LLM must infer from abbreviations (NSCLC, SCLC, HER2+), ICD codes, and narrative descriptions |
| **Extract mutation list from record** | Yes — reads NGS report text to identify gene-alteration pairs (EGFR L858R, ALK fusion, BRAF V600E, MET exon14, ROS1, etc.) | No | NGS reports are unstructured; no deterministic parser covers all phrasings across labs and report formats |
| **Evidence level for each identified mutation** | **NEVER** — LLM must NOT state an evidence level from training data, even for well-known mutations like EGFR L858R | Yes — `oncokb_query_skill(gene, alteration, tumor_type)` MANDATORY for every mutation in the extracted list | Evidence levels change as new trials are published. LLM training data is stale and not auditable. A wrong evidence level directly determines whether a patient receives a targeted drug. Every mutation must be tool-queried, no exceptions |
| **CNS penetrance for each candidate drug** | **NEVER** — LLM must NOT state a penetrance rate or BBB classification from training data | Yes — `cns_drug_db_skill(drug_name)` MANDATORY for every candidate drug identified in Step 2 results | Wrong CNS penetrance leads directly to incorrect drug selection for brain metastasis patients. This value must come from the curated pharmacokinetics database every time |
| **Treatment line calculation** | No — LLM must not guess from narrative alone | Yes — count completed prior therapy lines from the structured treatment history extracted in Step 1; arithmetic count, not LLM inference | Treatment line is a count of completed regimens, not a judgment. Counting is deterministic |
| **NCCN guideline lookup** | No | Yes — `grep` on `workspace/sandbox/NCCN_CNS.md`: one targeted grep per query combining tumor type and systemic therapy keywords | Pre-parsed local file; a single targeted grep returns exact matched lines deterministically. Multiple broad greps are wasteful and prohibited |
| **PubMed search (fallback only)** | No — LLM must not invent PMIDs or abstract content | Yes — `pubmed_search_skill(query, max_results)` invoked only when NCCN + OncoKB results are insufficient for a recommendation | PubMed is a last resort. Invoking it before exhausting NCCN and OncoKB is a protocol violation |
| **Histology interpretation** | Yes — classifies adenocarcinoma vs squamous vs SCLC vs other from unstructured pathology narrative | No | Requires contextual NLP; no lookup table covers all phrasings |
| **Systemic control status classification** | Yes — classifies as controlled / stable / progressive / unknown from clinical text | No | Clinical interpretation of free-text progression language; not rule-extractable without structured imaging data |
| **Final drug recommendation synthesis** | Yes — but ONLY after Steps 2–4 (oncokb_query_skill, cns_drug_db_skill, NCCN grep) have all returned results | No | Synthesis of tool-confirmed evidence levels, tool-confirmed CNS penetrance, and NCCN framework into a clinical recommendation is the SA's core latent value — but it is downstream of, not independent of, the deterministic steps |
| **KDP votes** | Yes — based on tool-confirmed mutation evidence, CNS penetrance, and NCCN framework gathered in prior steps | No (schema Pydantic validation enforces valid option sets) | Votes are latent judgment FROM deterministic facts; a vote must not be cast before all relevant tool calls have returned |
| **`decision_confidence` float** | Yes — final calibration | Partially — base score follows: Level 1 → 0.90, Level 2 → 0.70, Level 3 → 0.50, Level 4 → 0.30 per citation; final adjustment for clinical uncertainty is LLM judgment | Base confidence is rule-based per evidence level; the LLM adjusts for completeness and conflicting signals |
| **Citation self-verification** | No | Yes — `verified: true` is set only when the corresponding tool call (oncokb_query_skill, cns_drug_db_skill, pubmed_search_skill) positively returned the cited value | Prevents hallucinated citations; a citation without a matching tool return must have `verified: false` |
| **Routing (which agent runs next)** | No | Yes — `triage_resolver.py` and `dispatch_stage_1()` in orchestrator | This SA has no routing authority |

## Boundary Rules Summary

1. **Evidence levels are always tool-sourced.** Never state "EGFR L858R is Level 1" without
   having called `oncokb_query_skill(gene="EGFR", alteration="L858R", tumor_type=<type>)` in
   the current session and receiving that level in the return value.

2. **CNS penetrance is always tool-sourced.** Never state a BBB classification or penetrance
   rate without having called `cns_drug_db_skill(drug_name=<drug>)` in the current session.
   If the tool returns "not found", annotate with `[需专家复核]` and set `verified: false`.

3. **Treatment line is a count, not a judgment.** Count completed regimens from the
   structured history; do not infer the line number from narrative phrasing alone.

4. **NCCN lookup is deterministic.** Use a single targeted `grep` against the pre-parsed
   `workspace/sandbox/NCCN_CNS.md`. Never call `pdf-inspector` to read a raw NCCN PDF.

5. **PubMed is a fallback only.** Only invoke `pubmed_search_skill` when NCCN has no
   specific recommendation. Follow the fallback cascade: precise query first, simplified
   query second, mark `verified: false` and continue if both return zero results.
   Never retry an identical query.

6. **Never call imaging tools.** `analyze_image`, `pdf-inspector`, and any VLM skill
   belong exclusively to the imaging-specialist lane.

7. **Never call routing tools.** Dispatching is handled by `triage_resolver.py`.
