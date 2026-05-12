---
name: mdt-harness-workflow
version: 1.0.0
category: agent_harness
description: |
  Deterministic workflow-control protocol for the TianTan MDT Orchestrator.
  Use this skill whenever the Orchestrator needs run_dir context, SA output
  aggregation, cross-agent validation, KDP conflict calculation, claim
  aggregation, or audit sampling.
---

# MDT Harness Workflow Protocol

## Core Principle

The Orchestrator must decide clinical workflow steps, but it must not invent
filesystem paths, shell variables, or JSON merge logic.

All deterministic workflow operations must go through harness tools exposed by
`interactive_main.py`. These tools know the active `RUN_DIR`, inject the correct
environment variables, and write artifacts into the current run sandbox.

## Never Do These

- Do not ask the user for `RUN_DIR`.
- Do not read `active_run_dir.txt` manually.
- Do not call `write_file("$RUN_DIR/...")` or `write_file("/$RUN_DIR/...")`.
- Do not pass `$RUN_DIR` as a shell argument.
- Do not hand-merge `kdp_votes`, `CitedClaim`, or SA JSON outputs.
- Do not delegate deterministic aggregation or conflict calculation to
  `general-purpose`.
- Do not ask the user whether to debate or arbitrate. Use `activate_debate` and
  the conflict metrics.

## Required Harness Tool Sequence

After all required specialist SubAgents return:

1. Call `mdt_get_run_context`.
2. Call `mdt_aggregate_sa_outputs`.
3. Call `mdt_cross_agent_validate`.
4. Call `mdt_aggregate_votes`.
5. Call `mdt_calculate_conflicts`.

Use the returned JSON to decide:

- No conflict: continue to synthesis.
- Conflict and `activate_debate=false`: arbitrate directly.
- Conflict and `activate_debate=true`: run structured debate, then arbitrate.

Before Evidence Auditor sampling:

1. Call `mdt_aggregate_claims`.
2. Call `mdt_sample_audit_claims(patient_id=<patient_id>, write_instruction=true)`.
3. Instruct Evidence Auditor to read the generated `audit_instruction.txt`.

## Error Handling

If a harness tool returns `"ok": false`, do not ask the user for paths. Inspect
the returned `run_dir`, `stdout`, and `stderr`, then retry the same harness tool
once after correcting the preceding workflow step. If the same deterministic
tool fails twice, summarize the tool output in the final response and stop.

## Report Submission Boundary

Use `submit_mdt_report` only after:

- Evidence Auditor has passed or all remaining gaps are explicitly marked
  `[Evidence: Insufficient]`.
- The final report contains all required modules.
- Critical safety invariants are not violated.

`submit_mdt_report` is the only final write path for accepted MDT reports.
