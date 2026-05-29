# triage_skill — Documentation

## Overview

The triage skill is Phase 0 of the V9 MDT orchestrator. It performs
two-step clinical routing:

1. **Latent Extraction**: An LLM reads the patient record and extracts
   5 boolean clinical flags via `TriageIndicators` structured output.
2. **Deterministic Routing**: `triage_resolver.py` maps flags to a list
   of specialist sub-agents.

## Architecture

```
Patient Text → [LLM + TriageIndicators] → flags dict → [triage_resolver.py] → agent list
                    (Latent)                              (Deterministic)
```

## Clinical Flags

| Flag | Meaning |
|---|---|
| `has_cns_metastases` | Brain/CNS metastases confirmed or highly suspected, including CUP/metastatic workup of intracranial lesions |
| `primary_tumor_known` | Primary cancer type is diagnosed (not CUP) |
| `has_mass_effect_or_hydrocephalus` | Mass effect, midline shift, or hydrocephalus present |
| `needs_molecular_testing` | Molecular profiling is pending, incomplete, unavailable, or resistance/retesting is needed |
| `has_known_actionable_biomarker` | The record already reports a therapy-relevant biomarker needing molecular interpretation |

## Routing Rules

| Flag | Agent Triggered |
|---|---|
| (always) | `imaging-specialist` |
| `has_cns_metastases` | `radiation-oncology-specialist` |
| `has_mass_effect_or_hydrocephalus` | `neurosurgery-specialist` |
| `primary_tumor_known` | `primary-oncology-specialist` |
| `needs_molecular_testing` or `has_known_actionable_biomarker` | `molecular-pathology-specialist` |

## Test Evidence

### Unit Tests (Gate 7)

```
$ PYTHONPATH=. pytest skills_orchestrator/triage_skill/tests/unit/ -v
============================= test session starts ==============================
platform darwin -- Python 3.11.15, pytest-9.0.3
collected 10 items

test_triage_resolver.py::TestResolveTriageAgents::test_all_flags_true PASSED
test_triage_resolver.py::TestResolveTriageAgents::test_minimal_flags PASSED
test_triage_resolver.py::TestResolveTriageAgents::test_cns_only PASSED
test_triage_resolver.py::TestResolveTriageAgents::test_mass_effect_triggers_neurosurgery PASSED
test_triage_resolver.py::TestResolveTriageAgents::test_primary_known_triggers_oncology PASSED
test_triage_resolver.py::TestResolveTriageAgents::test_molecular_testing_triggers_pathology PASSED
test_triage_resolver.py::TestResolveTriageAgents::test_output_is_sorted PASSED
test_triage_resolver.py::TestResolveTriageAgents::test_empty_flags_dict PASSED
test_triage_resolver.py::TestResolveTriageAgents::test_extra_unknown_flags_ignored PASSED
test_triage_resolver.py::TestResolveTriageAgents::test_suspected_cns_also_triggers_radiation PASSED
============================== 10 passed in 0.02s ==============================
```

### Integration Tests (Gate 8)

```
$ pytest skills_orchestrator/triage_skill/tests/test_v9_triage_e2e.py -v
(requires LLM API key — see config.py for setup)
```
