# node_cross_validate — Reference Documentation

## Purpose

`node_cross_validate` is a **deterministic consistency gate** executed in
Phase 1.5A of the TiantanBM V9 LangGraph pipeline.  It runs immediately
after all 5 SubAgent Specialists (SA) have completed their individual
analyses (Phase 1) and before any statistical agreement measure is computed
or a debate is triggered.

Its sole responsibility is to detect **lateral (cross-agent) inconsistencies**
— protocol violations that arise from contradictory decisions across agents,
not within a single agent.  For example:

- Neurosurgery classifying a case as emergency while radiation recommends
  delivering whole-brain radiation first.
- Molecular pathology flagging OncoKB R1 resistance while oncology recommends
  a drug in the resistant class.

Because it is pure Python with no LLM component, the output is fully
deterministic: the same `sa_outputs` will always produce the same violation
list.

---

## 5 Consistency Rules (CR-001 through CR-005)

### CR-001: lesion_count_consistency

**Function**: `_check_lesion_count_consistency`

**What it checks**: Whether the lesion count reported by the imaging
specialist is consistent with descriptions in other agents' outputs.

**Agents**: `imaging-specialist` vs others

**Key field**: `imaging-specialist.lesion_count` (int or None)

**Current behavior**: If `lesion_count` is None, the rule passes with
"No imaging data to validate".  The current implementation is a simplified
pass-through that confirms the imaging data exists.  Future versions may
add cross-text keyword matching against other agents' rationale fields.

**Violation trigger**: Currently returns `True` (pass) in all cases.  Rule
exists as a registration placeholder for future enforcement.

---

### CR-002: surgery_radiation_mutual_exclusion

**Function**: `_check_surgery_radiation_mutual_exclusion`

**What it checks**: Whether neurosurgery has declared emergency urgency AND
radiation has recommended upfront WBRT or Hippocampal-sparing WBRT.
These two treatment plans are mutually exclusive — WBRT before emergency
craniotomy contradicts clinical protocol.

**Agents**: `neurosurgery-specialist` + `radiation-oncology-specialist`

**Key fields**:
- `neurosurgery-specialist.surgical_urgency`: must equal `"emergency"` to trigger
- `radiation-oncology-specialist.radiation_modality`: must be `"WBRT"` or `"Hippocampal-sparing WBRT"` to trigger

**Violation trigger**: Both conditions true simultaneously.

**Violation message format**:
```
CR-002 VIOLATION: neurosurgery-specialist recommends EMERGENCY surgery
but radiation-oncology-specialist recommends {modality}.
WBRT before emergency craniotomy contradicts clinical protocol.
```

---

### CR-003: treatment_line_consistency

**Function**: `_check_treatment_line_consistency`

**What it checks**: Whether the treatment line declared by
`primary-oncology-specialist` is consistent with:
1. Language in `neurosurgery-specialist`'s surgical rationale text
2. KDP `treatment_urgency` votes from neurosurgery, radiation, and oncology

**Agents**: `primary-oncology-specialist`, `neurosurgery-specialist`,
`radiation-oncology-specialist`

**Key fields**:
- `primary-oncology-specialist.treatment_line` (int)
- `neurosurgery-specialist.surgical_rationale` (List[str|Dict])
- `*.kdp_votes` (List[{kdp_id, chosen_option}])
- `imaging-specialist.midline_shift`, `imaging-specialist.mass_effect_level`

**Sub-checks**:
- If `treatment_line <= 1` but neurosurgery rationale mentions "多线治疗失败"
  (multi-line failure) — conflict.
- If `treatment_line >= 3` but neurosurgery rationale mentions "初治"
  (treatment-naive) — conflict.
- If `treatment_line == 0` (naive) AND any agent votes `Emergency_24h` AND
  imaging shows no midline shift or mass effect — soft conflict (unexplained
  emergency for a treatment-naive patient).

**Violation trigger**: Any of the sub-checks above.

---

### CR-004: mutation_drug_alignment

**Function**: `_check_mutation_drug_alignment`

**What it checks**: Whether the OncoKB resistance level reported by molecular
pathology is consistent with the drug recommended by primary oncology.

**Agents**: `molecular-pathology-specialist` + `primary-oncology-specialist`

**Key fields**:
- `molecular-pathology-specialist.oncokb_evidence_level`: must be `LEVEL_R1`,
  `LEVEL_R2`, `R1`, or `R2` to trigger
- `molecular-pathology-specialist.variant_details` (List[str])
- `primary-oncology-specialist.recommended_systemic_drug` (str)

**Violation trigger**: OncoKB R1/R2 resistance level detected, variant
contains "kras" (case-insensitive), and recommended drug contains a known
anti-EGFR keyword (cetuximab, panitumumab, 西妥, 帕尼).

**Rationale**: KRAS mutations predict resistance to anti-EGFR agents.
Recommending cetuximab or panitumumab to a KRAS-mutant patient violates
Safety Invariant SI-001.

**Violation message format**:
```
CR-004 VIOLATION: OncoKB {level} resistance detected for KRAS variant
but primary-oncology recommends '{drug}' (anti-EGFR).
Safety Invariant SI-001 also applies.
```

---

### CR-005: emergency_response

**Function**: `_check_emergency_response`

**What it checks**: Whether neurosurgery has explicitly classified the case
as emergency or elective when imaging shows mass effect or midline shift.

**Agents**: `imaging-specialist` + `neurosurgery-specialist`

**Key fields**:
- `imaging-specialist.midline_shift` (bool)
- `imaging-specialist.mass_effect_level`: `"moderate"` or `"severe"` to trigger
- `neurosurgery-specialist.surgical_urgency`: must be `"emergency"` or
  `"elective"` to pass

**Violation trigger**: Imaging shows `midline_shift=True` OR
`mass_effect_level in ["severe", "moderate"]`, but neurosurgery has NOT
set urgency to `"emergency"` or `"elective"`.

**Violation message format**:
```
CR-005 VIOLATION: imaging-specialist reports midline_shift={value},
mass_effect='{level}' but neurosurgery-specialist set
surgical_urgency='{value}'.
Mass effect requires explicit surgical evaluation.
```

---

## Output Format

### `conflicts_detected` (int)

Integer count of failed CR rules.  Range: 0–5.

### `conflict_records` (List[Dict])

Each record in the list represents a failed CR rule:

```python
{
    "rule_id":     "CR-002",
    "rule_name":   "surgery_radiation_mutual_exclusion",
    "description": "紧急手术与WBRT先行不可共存",
    "passed":      False,
    "message":     "CR-002 VIOLATION: ..."
}
```

Empty list `[]` when `conflicts_detected == 0`.

### `messages` (List[SystemMessage])

Exactly one `SystemMessage` appended to the conversation ledger:

- **No conflicts**: `"Cross-validation complete: 0 violations in 5 checks. All consistent."`
- **With conflicts**: `"Cross-validation complete: N violations in 5 checks. [CR-00X, ...]"`

---

## How This Feeds into the Debate Path

```
aggregate_stage_2
  ├── node_cross_validate      → conflicts_detected, conflict_records
  └── node_conflict_calculate  → kendall_w_approx, pairwise_kappa
          ↓
  aggregate_phase_1_5
          ↓
  route_after_phase_1_5
    if conflicts_detected > 0 OR conflict_score > threshold:
          ↓
      node_debate
        - Receives conflict_records to know WHICH rules failed
        - Runs structured debate between relevant agents
        - Produces debate_logs
          ↓
      aggregate_phase_1_6
          ↓
      node_evidence_audit  (Phase 2)
```

`node_debate` consumes `conflict_records` directly to understand what
discrepancies exist and which agents are in disagreement.  Each
`ViolationRecord.message` provides the specific clinical details the debate
must resolve.

---

## Architecture Notes

- **CLAUDE.md §5.3 hard rule**: `node_cross_validate` must be pure Python.
  Any LLM call inside this node is a hard architecture violation.
- **Fail-open**: Missing agents cause their rules to pass (not error).
- **Parallel**: Runs simultaneously with `node_conflict_calculate` via
  LangGraph fan-out from `aggregate_stage_2`.
- **Idempotent**: No side effects outside of the returned state dict.
