# Latent / Deterministic Boundary: molecular_pathology_sa

| Sub-step | Latent (LLM) | Deterministic (Tool / Python) | Justification |
|---|---|---|---|
| Extract biomarker list from NGS/IHC/FISH/PCR report | YES | | Requires NLU over clinical text. |
| Choose broad alteration category (`mutation`, `fusion`, `cna`, `hgvsg`, `genomic`) | Only as optional hint for ambiguity | `oncokb_query_skill` infers by default | Keeps endpoint selection out of latent reasoning. |
| Normalize OncoKB endpoint params and common aliases | NO | `oncokb_query_skill` | OncoKB expects official endpoint-specific syntax; replay must show exact attempted queries. |
| Evidence level for each mutation/fusion/CNA | NEVER | `oncokb_query_skill` | Evidence levels change and must be auditable. |
| Matched drug/regimen list | Grouping only | `oncokb_query_skill` returns candidate options | LLM may organize returned drugs but must not invent options. |
| Drug adverse reactions and monitoring | NEVER | `drug_label_lookup_skill` | Label safety and lab monitoring must come from DailyMed/openFDA. |
| Investigational trial options | Select actionable query terms | `clinical_trials_search_skill` | Trial IDs/status must be registry-derived. |
| PubMed emerging evidence | Query wording only | `pubmed_search_skill` | PMIDs and abstracts must be returned by API. |
| molecular_testing_need assessment | YES, after evidence results | | Requires clinical judgment about testing gaps. |
| KDP vote: `systemic_therapy_class` | YES, after evidence results | | Molecular SA votes on class support, not final regimen. |
| Final treatment recommendation | NO | | Owned by primary/medical oncology SA. |
| Surgery/radiation decisions | NO | | Owned by neurosurgery/radiation SAs. |
| Schema validation | | Pydantic `MolecularOutput` | Enforces required fields and type constraints. |

**Cardinal rules**:
1. Query OncoKB once per explicit non-negative biomarker.
2. Preserve multiple matched therapy options.
3. Query drug label safety for every candidate drug.
4. Keep clinical trials separate as investigational reference options.
5. Never read `NCCN_CNS.md`, never call `read_file`/`grep`, and never use filesystem evidence for this SA.
