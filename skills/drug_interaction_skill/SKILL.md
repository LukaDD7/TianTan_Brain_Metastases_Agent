---
name: drug-interaction
description: "Deterministic NLM RxNav API lookup for drug-drug interactions (DDI) between any two medications. MUST be called when a patient is on two or more medications and a new drug is being added or surgery is being considered — interaction severity must never be inferred from memory."
allowed_tools: ["drug_interaction_skill"]
---

## Tool Purpose

This skill exposes the registered Python tool `drug_interaction_skill`.
It queries the National Library of Medicine RxNav interaction API. Use it whenever a concrete drug pair affects surgery, systemic therapy, seizure control, steroid use, anticoagulation, or QT/hematologic risk.

---

## MUST CALL WHEN

- A new systemic agent is being added to a patient who is already on one or more medications.
- The patient is on any combination of: antineoplastic agents, AEDs (e.g., levetiracetam, valproate, phenytoin), corticosteroids (e.g., dexamethasone), anticoagulants, antiplatelets, or proton pump inhibitors.
- Surgery is being considered and the anesthesia team needs a medication interaction check before new perioperative drugs are introduced.
- Two or more targeted therapies are being considered for combination use.

Call this skill for every unique drug pair. If a patient is on Drug A and Drug B and you are adding Drug C, call it twice: (A, C) and (B, C). Also check (A, B) if not previously verified.

---

## MUST NOT infer from training data

- Interaction severity between any two specific drugs (e.g., do NOT write "dexamethasone probably induces osimertinib metabolism").
- CYP450 interaction predictions — these must come from the database.
- Whether a combination is safe to co-administer — always query.
- Mechanism of interaction (induction, inhibition, additive toxicity, QTc prolongation, etc.).

---

## Query Protocol

Call the registered tool directly. One drug pair per call.

```python
drug_interaction_skill(
    drug_a="{generic_drug_1}",
    drug_b="{generic_drug_2}"
)
```

Example:
```python
drug_interaction_skill(drug_a="osimertinib", drug_b="dexamethasone")
```

Drug names should be lowercase generic names. Both `drug_a` and `drug_b` are required; their order does not affect the result. Legacy `drug1`/`drug2` names exist only for old citation replay and are not accepted by the agent-facing schema.

---

## Output Format

The tool returns a JSON string. Important fields:

| Field | Meaning |
|---|---|
| `status` | `success` when RxNav lookup completed; `error` when a drug/API lookup failed |
| `drug_a`, `drug_b` | Queried generic drug names |
| `interaction_found` | Boolean derived from RxNav output |
| `source` | `NLM RxNav Interaction API` |
| `source_text` | Human-readable RxNav result, including source/severity/clinical guidance when present |

**Decision rules after receiving output:**

- `interaction_severity: "contraindicated"`: Combination is prohibited — must appear as a hard block in the report.
- `interaction_severity: "major"`: Escalate to prescribing physician; include explicit monitoring or dose adjustment requirement.
- `interaction_severity: "moderate"`: Note in report with monitoring recommendation.
- `interaction_found: false`: State only "No interaction reported by NLM RxNav for this pair"; this does not prove safe co-administration or rule out every interaction source.

**Citation format:**
When using this in an SA `CitedClaim`, include:

```json
{
  "citation": "NLM RxNav Interaction API: {drug_a} + {drug_b}",
  "citation_type": "drug_label",
  "tool_name": "drug_interaction_skill",
  "tool_args_json": "{\"drug_a\":\"osimertinib\",\"drug_b\":\"dexamethasone\"}",
  "source_core_summary": "{concise interaction result copied from source_text}"
}
```

If `status=error`, do not cite it as positive evidence. State that RxNav lookup failed and seek drug label or pharmacist review.
