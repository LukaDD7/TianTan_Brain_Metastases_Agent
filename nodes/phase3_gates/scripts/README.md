# Scripts: phase3_gates

All three gate nodes are implemented as functions in:

```
core/v9_orchestrator_graph.py
  :: node_gate_1(state: MDTState)
  :: node_gate_2(state: MDTState)
  :: node_gate_3(state: MDTState)
```

## Safety invariant implementation

Gate 3 delegates to:
```
core/safety_invariants.py :: run_safety_check(report_text, sa_outputs)
```

## Manual invocation (for debugging)

```bash
cd /Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph
PYTHONPATH=. python -c "
import json
from core.v9_orchestrator_graph import node_gate_1, node_gate_2, node_gate_3

report = json.dumps({
    'executive_summary': 'SRS recommended.',
    'treatment_plan': 'SRS 18Gy x1 per RTOG 9005.',
    'confidence_assessment': {'overall': 'High'},
    'follow_up_actions': ['MRI in 6 weeks'],
})

# Gate 1
g1 = node_gate_1({'egr_score': 0.9})
print('Gate 1:', g1['gate_1_passed'])

# Gate 2
g2 = node_gate_2({'final_report': report})
print('Gate 2:', g2['gate_2_passed'])

# Gate 3
g3 = node_gate_3({'final_report': report, 'sa_outputs': []})
print('Gate 3:', g3['gate_3_passed'])
print('Critical violations:', g3['gate_3_critical_violations'])
"
```
