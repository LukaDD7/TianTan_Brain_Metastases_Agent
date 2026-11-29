---
name: drug-label-lookup
description: Drug label safety lookup for molecular pathology. Use after OncoKB returns a candidate drug to retrieve DailyMed/openFDA adverse reactions, warnings, and monitoring requirements.
---

# Drug Label Lookup

Call `drug_label_lookup_skill(drug_name=<drug>)` for every candidate drug surfaced by OncoKB or molecular evidence.

Use the returned sections only. Do not infer adverse reactions, boxed warnings, renal/hepatic monitoring, CBC/platelet checks, ECG/QTc monitoring, or ILD/pneumonitis surveillance from memory.

Record label claims with `citation_type="drug_label"` and `verification_method="drug_label_api"`.
