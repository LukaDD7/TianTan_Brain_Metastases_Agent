---
name: drug-interaction
description: "Deterministic NLM RxNav API lookup returning interaction_severity, mechanism, and recommendation for a drug pair. MUST be called when a patient is on two or more medications and a new drug or surgery is being considered — never infer interaction severity from training data."
---

Query once per drug pair. Cover all new combinations being introduced. Do not infer CYP or DDI risk from memory.

Full protocol: `/skills/drug_interaction_skill/SKILL.md`
