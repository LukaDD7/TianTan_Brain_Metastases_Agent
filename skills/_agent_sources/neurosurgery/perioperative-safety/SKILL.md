---
name: perioperative-safety
description: "Deterministic local database lookup returning holding_days_before and restart_days_after surgery for each medication. MUST be called for every drug a patient is on when surgery or SRS is being considered — never infer washout windows from training data."
---

Query once per medication on the patient's list when surgery is planned. Do not guess holding or restart intervals.

Full protocol: `/skills/perioperative_safety_skill/SKILL.md`
