---
name: clinical-trials-search
description: ClinicalTrials.gov investigational option lookup for molecular pathology. Use to list recruiting or not-yet-recruiting trials for actionable biomarkers and candidate drugs.
---

# Clinical Trials Search

Call `clinical_trials_search_skill(condition=<tumor>, biomarker=<gene alteration>, drug=<drug>, recruiting_only=true, max_results=5)` for actionable biomarkers.

Trial output is an exploratory clinician-reference list, not standard-of-care. Keep it separate from `therapy_options`.

Record trial claims with `citation_type="clinical_trials_gov"` and `verification_method="clinicaltrials_api"`.
