---
name: mdt-harness-workflow
description: Deterministic TianTan MDT harness operations. Use when the Orchestrator needs active run context, SA output aggregation, cross-agent validation, KDP vote aggregation, conflict calculation, claim aggregation, or audit sampling.
---

# MDT Harness Workflow

Use the `mdt_*` harness tools for deterministic workflow operations. Do not
invent RUN_DIR paths, hand-merge JSON, or delegate aggregation/statistics to a
general-purpose agent.

For the full protocol, read `/skills/mdt_harness_workflow_skill/SKILL.md`.
