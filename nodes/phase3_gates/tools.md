# Tool / API Surface: phase3_gates

All three gate nodes call NO LLM. All logic is deterministic Python.

## Gate 1 — no external tools

Pure float comparison:
```python
egr = state.get("egr_score", 0.0)
passed = (egr or 0.0) >= EGR_THRESHOLD  # EGR_THRESHOLD = 0.85
```

## Gate 2 — no external tools

Standard library JSON parsing:
```python
import json
report_dict = json.loads(final_report)
required_keys = {"executive_summary", "treatment_plan", "confidence_assessment", "follow_up_actions"}
missing = [k for k in required_keys if not report_dict.get(k)]
passed = len(missing) == 0
```

## Gate 3 — run_safety_check

| Function | Source | Signature |
|---|---|---|
| `run_safety_check` | `core/safety_invariants.py` | `(report_text: str, sa_outputs: Optional[Dict[str, Any]] = None) -> Dict[str, Any]` |

### run_safety_check return schema
```python
{
    "passed": bool,
    "critical_violations": [{"rule_id": str, "message": str, ...}, ...],
    "major_violations":    [...],
    "minor_violations":    [...],
    "total_violations":    int,
    "summary":             str,
}
```

### Gate 3 one-veto rule
```python
critical = result.get("critical_violations", [])
passed = len(critical) == 0  # ANY critical violation blocks submission
```

## Gate 2 required sections (4 keys)

1. `executive_summary`
2. `treatment_plan`
3. `confidence_assessment`
4. `follow_up_actions`
