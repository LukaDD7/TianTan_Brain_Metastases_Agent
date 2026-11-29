---
name: perioperative-safety
description: "Deterministic local database lookup for perioperative drug holding windows (days to hold before surgery, days before restart after surgery). MUST be called for every medication a patient is on when surgery or SRS is being considered — holding windows must never be inferred from memory."
allowed_tools: ["perioperative_safety_skill"]
---

## Tool Purpose

This skill exposes the registered Python tool `perioperative_safety_skill`.
It performs a deterministic lookup against `skills/perioperative_safety_skill/data/perioperative_holding_db.json`.
Use it to support perioperative stop/restart recommendations; do not infer holding windows from memory.

---

## MUST CALL WHEN

- Surgery (craniotomy, resection, biopsy) or SRS is being recommended or considered for a patient.
- The patient is on ANY of the following drug classes: targeted therapy (TKIs), anti-VEGF agents (bevacizumab), anticoagulants, antiplatelets, corticosteroids, antiepileptics (AEDs), or chemotherapy.
- A new surgical or radiation plan is being generated and the current medication list has not yet been checked.

Call this skill once per drug on the patient's medication list. If a patient is on bevacizumab + aspirin + levetiracetam, call it three times.

---

## MUST NOT infer from training data

- Holding windows (days before surgery) for any drug (e.g., do NOT write "aspirin is probably held 7 days" without querying).
- Restart intervals (days after surgery) for any drug.
- Whether a drug requires washout vs. can be continued perioperatively.
- Evidence grade behind any perioperative recommendation.
- Special protocols (e.g., anti-VEGF washout for wound healing, anticoagulant bridging).

---

## Query Protocol

Call the registered tool directly. One drug per call.

```python
perioperative_safety_skill(
    drug_name="{generic_drug_name}",
    procedure_type="craniotomy"
)
```

Example:
```python
perioperative_safety_skill(drug_name="bevacizumab", procedure_type="craniotomy")
```

`drug_name` is required and should be a generic name where possible: `bevacizumab`, `aspirin`, `levetiracetam`, `dexamethasone`. The legacy `drug` alias is reserved for old citation replay and is not exposed to agents.

---

## Output Format

The tool returns a JSON string. Important fields:

| Field | Meaning |
|---|---|
| `status` | `success` when the local DB has a matching drug; `no_hits` when it does not |
| `drug_name` | Queried generic drug name |
| `procedure_type` | Procedure context supplied to the tool |
| `source` | `local_perioperative_holding_db` |
| `source_text` | Human-readable holding/restart guidance and evidence line |

**Decision rules after receiving output:**

- If `holding_days_before` > 0: include an explicit pre-operative medication stop date in the surgical plan.
- If `restart_days_after` > 0: include an explicit post-operative restart date in the plan.
- If `special_notes` contains a condition (e.g., "confirm wound closure before restarting anti-VEGF"): surface this as a required surgical team action item.

**Citation format:**
When using this in an SA `CitedClaim`, include:

```json
{
  "citation": "Local perioperative holding DB: {drug_name}",
  "citation_type": "local_guideline",
  "tool_name": "perioperative_safety_skill",
  "tool_args_json": "{\"drug_name\":\"bevacizumab\",\"procedure_type\":\"craniotomy\"}",
  "source_core_summary": "{concise stop/restart guidance copied from source_text}"
}
```

If `status=no_hits`, do not cite it as positive evidence. State that local data were unavailable and seek drug label or PubMed support.
