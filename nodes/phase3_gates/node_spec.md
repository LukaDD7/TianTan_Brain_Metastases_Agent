# Node Spec: phase3_gates

## Three sequential nodes: node_gate_1, node_gate_2, node_gate_3

## State: node_gate_1
- State reads: egr_score (float)
- State writes: gate_1_passed (bool), messages
- Edge out: node_gate_2 if passed, END if failed

## State: node_gate_2
- State reads: final_report (str, JSON)
- State writes: gate_2_passed (bool), messages
- Edge out: node_gate_3 if passed, END if failed

## State: node_gate_3
- State reads: final_report (str), sa_outputs (list)
- State writes: gate_3_passed (bool), gate_3_critical_violations (list), safety_audit_json (str), messages
- Edge out: END (always, gate_3 is terminal)

## Reducers: add_messages for messages, direct assign for booleans
