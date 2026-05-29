# Latent / Deterministic Boundary: neurosurgery_sa

| Sub-step | Latent (LLM) | Deterministic (Tool / Python) | Justification |
|---|---|---|---|
| Assess surgical indication from imaging data | ✅ Clinical judgment | | Requires reasoning about mass effect, lesion size, location, midline shift, eloquent area involvement, and primary tumor type. |
| Assess surgical urgency | ✅ Clinical judgment | | Urgency is a clinical synthesis of mass-effect severity and patient stability; no deterministic rule covers all combinations. |
| Assess anesthesia risk (ASA physical status) | ✅ Clinical judgment | | Requires integration of comorbidities, age, cardiac/pulmonary history — NLU-heavy, no deterministic formula. |
| **Medication holding windows for each drug** | ❌ NEVER | ✅ `perioperative_safety_skill` MANDATORY per drug | Patient safety — wrong holding windows (e.g., "hold aspirin 5 days" instead of 7) cause intraoperative bleeding or perioperative clot events. LLM memory must not substitute a database lookup. |
| **Drug-drug interaction check** | ❌ NEVER | ✅ `drug_interaction_skill` MANDATORY when ≥2 drugs | Interaction severity cannot be reliably inferred from training data. RxNav API provides an auditable, deterministic result. |
| NCCN surgical indication thresholds | | ✅ `grep -i "surgical\|resection\|biopsy\|midline" workspace/sandbox/NCCN_CNS.md` | Thresholds (e.g., midline shift >5 mm, single lesion >3 cm) are explicitly stated in the guideline; they must be read from NCCN text, not recalled from training data. |
| KDP votes (surgery_indication, treatment_urgency, local_therapy_modality) | ✅ Based on gathered facts | | Synthesised after deterministic tool results are collected; no single deterministic rule can replace clinical synthesis. |
| Schema validation of NeurosurgeryOutput | | ✅ Pydantic `NeurosurgeryOutput` via `with_structured_output` | Enforces required fields and type constraints deterministically. |
| Serialisation into MDTState.sa_outputs | | ✅ Orchestrator Python | No LLM involvement. |

**Cardinal rules**:
1. `perioperative_safety_skill` must be called individually for **every** medication identified in the patient record. The `medication_holding` field in `NeurosurgeryOutput` is populated exclusively from these tool results — never from LLM parametric memory.
2. `drug_interaction_skill` must be called for every drug pair when ≥2 relevant medications are present.
3. The NCCN grep must be executed before finalising surgical indication; no NCCN threshold may be stated from memory.
