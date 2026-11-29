# Problem: node_debate

## Goal
Phase 1.6 Structured Debate: when conflicts are detected, give minority-position
SAs up to 2 Round-Robin turns to revise or defend; resolved conflicts become
consensus, persisting conflicts are flagged as dissenting opinions for the
orchestrator.

## Anti-goals
- Does NOT call deepagents — each turn is a single bounded LLM call.
- Does NOT invent new clinical recommendations beyond what SAs already produced.
- Does NOT run when `conflicts_detected == 0` (conditional routing skips it).
- Does NOT block indefinitely — hard cap of 2 rounds per KDP conflict.
- Does NOT re-run cross-validation — `conflict_records` are read-only input.

## Upstream
- `conflict_records: List[Dict]` — from `node_cross_validate` (CR rule violations)
  and `node_conflict_calculate` (KDP statistical conflicts)
- `sa_outputs: List[Dict]` — original SA reports for context
- `messages: List[BaseMessage]` — full MDT session context

## Downstream
- `debate_logs: List[str]` — appended to global list via `operator.add`
- `conflict_records: List[Dict]` — updated: resolved → `resolved: True`,
  unresolved → `escalated: True`
- `messages: List[BaseMessage]` — SystemMessage with debate summary

## Context Resolutions
- Architecture diagram specifies "≤2 轮 Round-Robin，仅当 complex 病例 ∩ 检测到冲突"
- Each debate turn uses the minority SA's SKILL.md as system prompt so it stays
  in its clinical lane and doesn't hallucinate outside its specialty.
- "Position changed" = minority agent outputs a different `revised_option` from
  its original minority option. No acceptance check from majority needed for v1.
