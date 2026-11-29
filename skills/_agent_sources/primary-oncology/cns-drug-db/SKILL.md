---
name: cns-drug-db
description: "Deterministic local database lookup returning CNS penetrance class (high/medium/low/none), CSF/plasma ratio, and intracranial ORR. MUST be called before recommending any systemic agent for CNS metastases — never infer CNS penetrance from training data."
---

Query once per drug being considered for CNS metastases. Do not estimate penetrance class or iORR from memory.

Full protocol: `/skills/cns_drug_db_skill/SKILL.md`
