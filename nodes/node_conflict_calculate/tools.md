# Tool / API Surface: node_conflict_calculate

This node calls NO LLM tools. All computation is pure deterministic Python
imported from `tools/conflict_calculator.py`.

## Internal Python Functions

| Function | Signature | Purpose |
|---|---|---|
| `compute_per_kdp_agreement` | `(data: Dict[str, Dict[str, str]], kdps: List[str]) -> Tuple[Dict[str, float], List[Dict]]` | Counts majority votes per KDP, returns agreement rates and conflict records |
| `compute_kendall_w_approx` | `(per_kdp: Dict[str, float]) -> float` | Returns mean of per-KDP agreement rates as categorical W approximation |
| `cohens_kappa` | `(votes_a: List[str], votes_b: List[str]) -> float` | Computes Cohen's kappa for two rater vote vectors, ignoring abstentions |

## Standard KDP List (_STANDARD_KDPS)

Defined in `core/v9_orchestrator_graph.py` line 214:

1. `local_therapy_modality`
2. `surgery_indication`
3. `systemic_therapy_class`
4. `treatment_urgency`
5. `molecular_testing_need`

## Abstention Handling

Values in `{"Not_Applicable", "N/A", "NA", "none", "None", ""}` are treated as
abstentions and excluded from both kappa and per-KDP agreement calculations.
Two agents with no overlapping valid KDPs → kappa defaults to 1.0 (no conflict).
