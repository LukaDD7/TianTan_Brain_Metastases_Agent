# Node Spec: node_conflict_calculate

## State reads
- sa_outputs: List[Dict] — each entry {"agent": str, "output": dict with optional "kdp_votes": list}

## State writes
- kendall_w_approx: float (0.0–1.0, higher = more agreement)
- pairwise_kappa: float (mean Cohen's kappa across all agent pairs)
- messages: SystemMessage appended with Phase 1.5B summary

## Reducers
- messages: add_messages (appends, deduplicates by message ID)
- kendall_w_approx, pairwise_kappa: direct assign (no concurrent writer)

## Edges
- In: aggregate_stage_2 (via conditional fan-out alongside node_cross_validate)
- Out: aggregate_phase_1_5 (join point before route_after_phase_1_5)
