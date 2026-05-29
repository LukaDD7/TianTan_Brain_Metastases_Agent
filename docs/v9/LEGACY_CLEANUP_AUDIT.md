# Legacy Cleanup Audit

Date: 2026-05-14

This audit records the current cleanup boundary for the `v9-langgraph-refactor` branch.

## Archived In This Pass

- `interactive_main.py` → `archive/v8_legacy/runtime/interactive_main.py`
- `agents/` → `archive/v8_legacy/agents/`
- `skills/mdt_harness_workflow_skill/` → `archive/v8_legacy/skills/mdt_harness_workflow_skill/`
- `skills/_agent_sources/orchestrator/mdt-harness-workflow/` → `archive/v8_legacy/skills/_agent_sources/orchestrator/mdt-harness-workflow/`
- `tools/aggregate_*.py` and `tools/audit_sampler.py` → `archive/v8_legacy/tools/`
- `core/budget_enforcement_middleware.py` → `archive/v8_legacy/core/budget_enforcement_middleware.py`
- `utils/run_dir.py` and `utils/subagent_full_logging.py` → `archive/v8_legacy/utils/`
- old maintenance scripts → `archive/v8_legacy/scripts/`
- v5-v8 architecture/runtime/test documents → `docs/archive/v8_legacy/`
- old v8.2 root TODO → `docs/archive/v8_legacy/TODO_v8_2.md`
- old architecture and research-problem diagrams → `docs/archive/v8_legacy/assets/`
- active V9 graph image → `docs/v9/v9_graph.png`

## Already Removed From Active Tree

These tracked legacy trees are absent from the current working tree and show as deletions until committed:

- `analysis/` — old evaluation analysis outputs and blind-review artifacts.
- `baseline/` — direct LLM / RAG / websearch baseline implementations and results.
- `deep_agent_docs/` — copied DeepAgents documentation snapshots.
- `archive_old_pdf_inspector/` — superseded PDF inspector implementation.
- old sample reports and historical sandbox tarballs under dated archive folders.
- top-level temporary images and conversation transcripts.

## Intentionally Retained

- `skills/*_skill/` — canonical tool skills still used by V9 wrappers and specialist configs.
- `skills/_agent_sources/*` — specialist lane wrappers. The v8 orchestrator harness wrapper has been archived.
- `core/safety_invariants.py`, `core/guardrail_runner.py`, `tools/cross_agent_validator.py`, `tools/conflict_calculator.py` — older modules that remain part of the clinical safety/validation core.
- `docs/SAFETY_INVARIANT_SCOPING.md` and `docs/dose_source_analysis.md` — still useful clinical safety references.

## Next Cleanup Gate

Review remaining broad legacy modules that may still be useful for research
workflows (`evaluation/llm_as_judge.py`, `core/experience_library.py`,
`core/arbitration_weights.py`) before deciding whether they are part of V9
runtime, V9 research tooling, or archive material.
