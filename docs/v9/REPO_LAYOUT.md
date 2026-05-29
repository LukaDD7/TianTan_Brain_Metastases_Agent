# V9 LangGraph Repository Layout

This branch treats LangGraph as the active orchestration framework. Legacy v7/v8 artifacts are preserved for auditability, but should not be used as runtime entry points.

## Active V9 Surface

- `core/v9_state.py` — global `MDTState` and reducers.
- `core/v9_orchestrator_graph.py` — LangGraph orchestration entry.
- `core/sa_configs.py` — specialist registry, decoupled from `interactive_main.py`.
- `schemas/v9_triage_schema.py` — structured triage extraction schema.
- `skills_orchestrator/triage_skill/` — latent extraction plus deterministic triage resolver.
- `skills_sa/*_sa/` — V9 specialist prompts, contracts, docs, and invocation wrappers.
- `nodes/` — V9 graph node specs and deterministic node implementations.
- `core/trace_recorder.py` — LangGraph trace and SA checkpointer support.
- `tests/unit/` and `tests/e2e/` — current V9 validation surface.
- `docs/v9/v9_graph.png` — current graph diagram.

## Shared Clinical Core

These modules predate V9 but remain relevant because the graph still calls them or depends on their schemas:

- `schemas/v6_expert_schemas.py`
- `tools/cross_agent_validator.py`
- `tools/conflict_calculator.py`
- `core/safety_invariants.py`
- `core/guardrail_runner.py`
- `core/schema_utils.py`
- `core/shared_tools/`
- canonical tool skills under `skills/*_skill/`

Do not archive these only because their headers mention v7/v8. Archive them only after a V9-native replacement exists and tests cover the clinical invariants.

## Archived Legacy

- `archive/v8_legacy/runtime/interactive_main.py` — old DeepAgents harness entry.
- `archive/v8_legacy/agents/` — old prompt modules.
- `archive/v8_legacy/scripts/` — old cleanup, smoke, batch, and diagram scripts.
- `archive/v8_legacy/tools/` — old run_dir aggregators and audit sampler.
- `archive/v8_legacy/skills/` — old v8 harness workflow skill.
- `archive/v8_legacy/core/` and `archive/v8_legacy/utils/` — old runtime helper middleware and run_dir logging utilities.
- `docs/archive/v8_legacy/` — old v5-v8 architecture, runtime, test, and planning documents.
- Historical analysis/baseline/result trees have been removed from the active branch and remain recoverable from git history.

## Known Transitional Debt

- Some research/evolution modules still predate V9. Treat them as candidate research tooling, not runtime dependencies, until explicitly wired into the graph.
