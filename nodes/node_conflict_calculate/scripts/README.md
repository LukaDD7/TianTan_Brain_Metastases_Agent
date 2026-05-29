# Scripts: node_conflict_calculate

This node contains no standalone scripts. The node function itself is the
primary artifact.

## Entry point

```
core/v9_orchestrator_graph.py :: node_conflict_calculate(state: MDTState)
```

Called automatically by LangGraph as part of the Phase 1.5 fan-out from
`aggregate_stage_2`.

## Math implementations

```
tools/conflict_calculator.py
```

Contains:
- `cohens_kappa(votes_a, votes_b)` — pairwise Cohen's kappa
- `compute_per_kdp_agreement(data, kdps)` — per-KDP majority agreement rates
- `compute_kendall_w_approx(per_kdp)` — categorical W approximation

## Manual invocation (for debugging)

To test the math functions in isolation:

```bash
cd /Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph
PYTHONPATH=. python -c "
from tools.conflict_calculator import cohens_kappa, compute_per_kdp_agreement, compute_kendall_w_approx

votes = {
    'imaging-specialist':    {'local_therapy_modality': 'SRS', 'surgery_indication': 'No_Surgery'},
    'neurosurgery-specialist':{'local_therapy_modality': 'SRS', 'surgery_indication': 'Elective_Surgery'},
}
kdps = ['local_therapy_modality', 'surgery_indication', 'systemic_therapy_class', 'treatment_urgency', 'molecular_testing_need']
per_kdp, conflicts = compute_per_kdp_agreement(votes, kdps)
print('per_kdp:', per_kdp)
print('W approx:', compute_kendall_w_approx(per_kdp))
"
```
