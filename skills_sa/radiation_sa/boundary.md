# Latent / Deterministic Boundary: radiation_sa

| Sub-step | Latent (LLM) | Deterministic (Tool / Python) | Justification |
|---|---|---|---|
| Read patient record, imaging output, and primary-oncology histology output | ✅ Medical NLU | | Interpreting cancer type, lesion count, lesion diameter, ECOG/KPS, radioresistance signals from narrative text requires LLM reasoning. |
| Radioresistance classification (is_radioresistant_histology) | ✅ Clinical judgment | | Semantic judgment: melanoma/RCC = radioresistant → prefer single-fraction high-dose SRS. Integrates histology from primary-oncology-specialist output. |
| SRS vs WBRT vs fSRT modality selection | ✅ Clinical judgment based on lesion count/size | | Decision tree requires synthesising lesion count, sizes, patient prognosis, and histology. |
| Cognitive protection consideration (delay WBRT in EGFR+ patients) | ✅ Clinical judgment | | Context-dependent reasoning: long survival expectancy + EGFR+ → prefer SRS/fSRT to preserve cognition. |
| **Dose values (Gy) and fractionation** | ❌ NEVER | ✅ Guideline ACI lookup with physical line provenance | Doses are protocol-defined values in guideline text. Wrong doses are a direct patient safety issue. LLM training data must never be the sole source. |
| **Dual-track verification of dose** | ❌ NEVER | ✅ Cross-check independent guideline passages or guideline + PubMed support where applicable | Safety requirement: `dose_dual_track_verified = True` only after independent traceable evidence confirms the same Gy value. |
| PubMed search for efficacy data | | ✅ `pubmed_search_skill(queries=[...], max_results_per_query=...)` | Used when guideline evidence is insufficient or a trial-level supplement is needed. Returns real PMIDs; LLM must not fabricate citations. |
| KDP votes (local_therapy_modality, treatment_urgency) | ✅ Based on modality decision | | Synthesised clinical judgment; no deterministic rule replaces it. |
| Radionecrosis risk score estimation | ✅ Clinical judgment | | Probabilistic assessment based on total dose, lesion size, prior irradiation history; no deterministic formula covers all combinations. |
| Schema validation of RadiationOutput | | ✅ Pydantic `RadiationOutput` + `RecommendedRegimen` via `with_structured_output` | Enforces field types and dose range constraints (0–80 Gy) deterministically. |
| Serialisation into MDTState.sa_outputs | | ✅ Orchestrator Python | No LLM involvement. |

**Cardinal rules**:
1. All Gy values in `recommended_regimens` and `dose_fractionation` must originate from traceable guideline/PubMed evidence. No dose may be stated from LLM parametric memory.
2. `dose_dual_track_verified` must be `True` only after independent traceable evidence confirms the same value. If dual-track verification fails, the field must be `False` and the dose must be flagged as unverified.
3. `pubmed_search_skill` supplements or fills gaps; it does not substitute for guideline lookup when guideline evidence is available.
