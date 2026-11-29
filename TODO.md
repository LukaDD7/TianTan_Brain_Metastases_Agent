# TODO — V9 LangGraph Refactor Branch

> Current branch: `v9-langgraph-refactor`
> Runtime target: `core/v9_orchestrator_graph.py`
> Legacy runtime: archived under `archive/v8_legacy/`

## Immediate Validation

- Use the leakage-controlled independent-case inputs by default:
  - `patient_input/demo_set_a_field_packets/`
  - `patient_input/demo_set_b_field_packets/`
- Do not use the old `_V2/_V3` sequential visit interpretation for current evaluation. Every Excel `id` is one independent case.
- Confirm generated Agent inputs do not expose decision/outcome field names or values:
  - `入院诊断`
  - `出院诊断`
  - `诊疗经过`
  - `出院时间`
  - `病理诊断`
- Run the V9 unit and E2E tests after each graph or schema change:
  ```bash
  PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q tests/unit tests/e2e
  ```
- Confirm no V9 runtime module imports `interactive_main.py`.
- Confirm each LangGraph node has a deterministic boundary: routing, cross-validation, conflict calculation, and gates should stay in Python.

## V9 Cleanup Backlog

- Continue reducing stale documentation references to archived v8 prompt files.
- Replace remaining run-dir based helper scripts with LangGraph trace/checkpointer paths where needed.
- Decide whether remaining CLI compatibility in shared tools should stay or move behind explicit scripts.
- Continue monitoring the new clinical evidence ACI:
  - broad terms such as `brain metastases`, `EGFR`, or `Gy` should return `too_many_hits`;
  - concrete clinical phrases should return compact passages;
  - no graph gate should treat `too_many_hits` as a critical safety violation by itself.
- Keep clinical safety modules (`core/safety_invariants.py`, `core/guardrail_runner.py`) active unless a V9-native replacement is implemented and tested.
- Decide whether to delete, archive, or clearly mark old patient input directories (`patient_input/demo_set_a/`, `patient_input/demo_set_b，0402/`) so future batch runs cannot accidentally use leaked or pseudo-sequential inputs.
- Batch-run representative cases from the new field-packet inputs and review:
  - PubMed/OncoKB/drug-label evidence usage;
  - multi-option treatment paths;
  - citation mapping and inline audit stability;
  - Module 7 prognosis content from Orchestrator rather than formatter templates.
- For the first full doctor-facing batch, use `scripts/run_field_packet_batch.py`
  with `--limit` first, then run demo_set_a and demo_set_b separately with `--execute`.

## Legacy Location

- Old v7/v8 documents: `docs/archive/v8_legacy/`
- Old v8 runtime entry: `archive/v8_legacy/runtime/interactive_main.py`
- Old maintenance scripts: `archive/v8_legacy/scripts/`
- Old runtime helper modules: `archive/v8_legacy/core/`, `archive/v8_legacy/utils/`
