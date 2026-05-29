# Gate 4 — Tools

## Primary Tool

### `cross_validate_outputs(outputs_by_agent: Dict[str, Dict]) -> Dict`

**Import path** (as used by `core/v9_orchestrator_graph.py`):
```python
from tools.cross_agent_validator import validate as cross_validate_outputs
```

**Source file**: `tools/cross_agent_validator.py`

#### Signature

```python
def validate(outputs: Dict[str, Any]) -> Dict[str, Any]:
    """Execute all consistency checks and return aggregated results."""
```

Aliased to `cross_validate_outputs` at import time.

#### Input

```python
outputs_by_agent: Dict[str, Dict[str, Any]]
```

A flat dict mapping canonical agent name to that agent's output dict:

```python
{
    "imaging-specialist":               { ...imaging output fields... },
    "primary-oncology-specialist":      { ...oncology output fields... },
    "neurosurgery-specialist":          { ...neuro output fields... },
    "radiation-oncology-specialist":    { ...radiation output fields... },
    "molecular-pathology-specialist":   { ...molecular output fields... },
}
```

Missing agents are tolerated — each CR rule that depends on a missing agent
returns `(True, "No data to validate")`.

#### Return Value

```python
{
    "all_consistent":   bool,          # True iff violations_count == 0
    "total_checks":     int,           # Always 5 (one per CR rule)
    "passed_checks":    int,           # 0–5
    "violations_count": int,           # 0–5 (= conflicts_detected in state)
    "checks":           List[Dict],    # All 5 check records (pass + fail)
    "violations":       List[Dict],    # Only failed check records (= conflict_records in state)
    "summary":          str,           # Human-readable summary string
}
```

Each check record (in `checks` and `violations`) has:

```python
{
    "rule_id":     str,   # e.g. "CR-002"
    "rule_name":   str,   # e.g. "surgery_radiation_mutual_exclusion"
    "description": str,   # e.g. "紧急手术与WBRT先行不可共存"
    "passed":      bool,
    "message":     str,   # detailed pass or violation message
}
```

#### Mapping to State Fields

| Return key        | MDTState field      |
|-------------------|---------------------|
| `violations_count` | `conflicts_detected` |
| `violations`       | `conflict_records`  |

#### Rules Executed (in order)

| # | Rule ID | Function                             | What it checks |
|---|---------|--------------------------------------|----------------|
| 1 | CR-001  | `_check_lesion_count_consistency`    | Imaging lesion_count vs other agents |
| 2 | CR-002  | `_check_surgery_radiation_mutual_exclusion` | Emergency surgery vs upfront WBRT |
| 3 | CR-003  | `_check_treatment_line_consistency`  | Oncology treatment_line vs other agents' language and KDP votes |
| 4 | CR-004  | `_check_mutation_drug_alignment`     | OncoKB R1/R2 resistance vs recommended drug |
| 5 | CR-005  | `_check_emergency_response`          | Imaging mass effect/midline shift vs neurosurgery urgency classification |

#### LLM Usage

None.  `validate()` is pure Python.  It executes synchronously with no I/O
beyond reading from the `outputs` dict argument.

## No Other Tools

`node_cross_validate` uses only the tool above.  It does not call:
- Any LLM or embedding model
- Any HTTP client or external API
- Any file system path
- Any database or cache
