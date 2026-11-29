# node_conflict_calculate

## When to use

`node_conflict_calculate` runs automatically in Phase 1.5B, in parallel with
`node_cross_validate`, after all Stage-1 and Stage-2 specialist agents have
submitted their outputs. It should always execute; there is no conditional
routing into it. Its purpose is to quantify how much the agents disagreed
across the 5 standard Key Decision Points (KDPs), giving downstream nodes
(orchestrator review, debate) a numeric handle on disagreement rather than
just a binary "conflicts detected" flag.

## KDP List (5 standard KDPs)

| KDP ID | Description |
|---|---|
| `local_therapy_modality` | SRS vs. WBRT vs. surgery vs. combination |
| `surgery_indication` | Whether surgical resection is indicated |
| `systemic_therapy_class` | Chemotherapy / targeted TKI / immunotherapy class |
| `treatment_urgency` | Urgency tier: emergent / urgent / elective |
| `molecular_testing_need` | Targeted panel / broad NGS / none |

## Contract summary

```
Input:   MDTState["sa_outputs"]
         List[{"agent": str, "output": {"kdp_votes": [{"kdp_id": str, "chosen_option": str}]}}]

Output:  MDTState["kendall_w_approx"]  float 0.0–1.0
         MDTState["pairwise_kappa"]    float (mean Cohen's kappa)
         MDTState["messages"]          one SystemMessage with Phase 1.5B summary
```

## Example state input / output

```python
# Input (excerpt from MDTState["sa_outputs"])
sa_outputs = [
    {
        "agent": "imaging-specialist",
        "output": {
            "kdp_votes": [
                {"kdp_id": "local_therapy_modality", "chosen_option": "SRS"},
                {"kdp_id": "surgery_indication",     "chosen_option": "No_Surgery"},
            ]
        }
    },
    {
        "agent": "neurosurgery-specialist",
        "output": {
            "kdp_votes": [
                {"kdp_id": "surgery_indication",     "chosen_option": "Elective_Surgery"},
                {"kdp_id": "local_therapy_modality", "chosen_option": "SRS"},
            ]
        }
    },
]

# Output written to MDTState
{
    "kendall_w_approx": 0.6,    # 3/5 KDPs agree (2 agents, surgery_indication conflicts)
    "pairwise_kappa":   0.0,    # kappa = 0 for this pair: one disagreement, one agreement
    "messages": [SystemMessage("[Phase 1.5B - Conflict Calculator] Kendall's W ≈ 0.600 ...")]
}
```

## Kendall's W approximation caveat

True Kendall's W is defined for ordinal rankings. Clinical KDPs are categorical
variables, not rankings, so the value computed here is the **mean per-KDP
agreement rate** — an acknowledged approximation used as an inter-rater
consistency proxy for reporting purposes. Interpret values as:

- 0.9–1.0: near-unanimous agreement, unlikely to need debate
- 0.7–0.9: moderate disagreement, review recommended
- < 0.7: substantial disagreement, debate node will receive full conflict records

## Known limits

1. **Abstention asymmetry**: An agent that votes on 1 KDP and an agent that
   votes on all 5 may produce kappa = 1.0 (no overlapping non-abstain pairs),
   which is optimistic. Cross-check with conflict_records from node_cross_validate.
2. **Small n instability**: With 2 agents and 5 KDPs, kappa has high variance.
   Results are most meaningful with 3+ voting agents per KDP.
3. **Not a clinical significance test**: A kappa of 0.6 does not mean the
   disagreement is clinically important — that judgment belongs to the debate
   node and orchestrator review.
4. **per_kdp_agreement not in MDTState**: It appears in the SystemMessage only;
   it is not stored as a dedicated MDTState field.

## Test Evidence

Run unit tests with:
```
cd /Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph
PYTHONPATH=. python -m pytest nodes/node_conflict_calculate/tests/ -v
```

## Test Evidence

```
......                                                                   [100%]
6 passed in 1.27s
```
