# Latent / Deterministic Boundary: radiation_sa

| Sub-step | Latent (LLM) | Deterministic (Tool / Python) | Justification |
|---|---|---|---|
| Read patient record, imaging output, and primary-oncology histology output | ✅ Medical NLU | | Interpreting cancer type, lesion count/size, KPS and radioresistance signals requires clinical language understanding. |
| Radioresistance classification | ✅ Clinical judgment | | Histology is one factor in modality selection, not an automatic dose rule. |
| SRS vs WBRT vs fSRT modality selection | ✅ Clinical judgment | | Requires synthesis of lesions, symptoms, cognition, prognosis and prior treatment. |
| Dose values and fractionation | Clinical selection from returned evidence | ✅ Guideline ACI retrieval with physical provenance | LLM training memory cannot be the source of a Gy value. |
| Citation replay metadata | ❌ NEVER self-report | ✅ Receipt binding from the exact evidence handle | Tool name, arguments, source identity and verification state come from execution records. |
| PubMed search for efficacy data | Query selection and interpretation | ✅ `pubmed_search_skill` returns actual records | Used only when guideline evidence is insufficient or a trial-level supplement is needed. |
| KDP votes | ✅ Clinical judgment | | Based on the modality decision and patient condition. |
| Radionecrosis risk | ✅ Qualitative clinical judgment | Numeric score only with an actual validated model and all inputs | Otherwise the score is null; qualitative risk remains visible. |
| Current-dose safety validation | | ✅ `core/safety_invariants.py` consumes `recommended_regimens` | No model-written dual-track flag participates in admission. |
| Schema validation and state serialisation | | ✅ Pydantic and orchestrator Python | Final persisted output retains the complete CitedClaim contract. |

**Cardinal rules**:
1. All Gy values in `recommended_regimens` and `dose_fractionation` must originate from traceable guideline/PubMed evidence, never LLM parametric memory.
2. A complete applicable source is enough; do not repeat a search solely to claim dual-track verification. Missing support remains an explicit evidence gap.
3. PubMed supplements or fills gaps; it does not replace available guideline lookup.
