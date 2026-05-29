# Latent / Deterministic Boundary: triage_skill

| Sub-step | Latent (LLM) | Deterministic (Python) | Justification |
|---|---|---|---|
| Read patient medical record | x |  | Requires medical NLU to interpret unstructured clinical text. |
| Extract `has_cns_metastases` flag | x |  | Semantic judgment: interpreting radiology reports for CNS involvement. |
| Extract `primary_tumor_known` flag | x |  | Semantic judgment: determining if a primary cancer type is diagnosed vs CUP. |
| Extract `has_mass_effect_or_hydrocephalus` flag | x |  | Semantic judgment: recognizing imaging terms (midline shift, herniation, etc). |
| Extract `needs_molecular_testing` flag | x |  | Semantic judgment: identifying pending/incomplete/resistance molecular workup. |
| Extract `has_known_actionable_biomarker` flag | x |  | Semantic judgment: recognizing therapy-relevant reported biomarkers. |
| **Validate extracted flags against TriageIndicators schema** |  | x | Pydantic `with_structured_output` enforces type constraints. |
| **Map flags to agent list** |  | x | `triage_resolver.py` — pure Python if/else rules, no LLM. |
| **Classify agents into Stage 1 vs Stage 2** |  | x | Substring match on agent name (imaging/pathology → Stage 1). |
| **Inject system message into MDTState** |  | x | Message construction is deterministic template formatting. |

The cardinal rule: **`triage_resolver.py` never calls an LLM**.  The LLM's
only job is to answer 5 boolean questions; routing logic is 100% Python.
