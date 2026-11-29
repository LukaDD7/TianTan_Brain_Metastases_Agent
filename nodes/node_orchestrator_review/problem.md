# Problem: node_orchestrator_review

## Goal
Synthesize the outputs of up to 5 SA agents (imaging, primary-oncology, molecular-pathology,
neurosurgery, radiation-oncology) plus the structured debate outcome into a single, clinically
coherent 9-module MDT final report (`MDTFinalReport`).

The node issues exactly one LLM call with `with_structured_output(MDTFinalReport)` to produce
the JSON-serialised report, then writes it to `final_report` on `MDTState`.

## Anti-goals
- **NOT a deep agent.** CLAUDE.md §5.3 is a hard architectural rule. `node_orchestrator_review`
  must never be refactored into a LangChain agent, ReAct loop, or tool-calling agent.
- **Does NOT introduce new clinical facts.** Every claim in the report must be traceable to
  an SA output already present in `sa_outputs`. The LLM may synthesize and paraphrase, but
  must not hallucinate diagnoses, drug recommendations, or biomarker statuses.
- **Does NOT create or modify citations.** All citations in `claim_citations` are extracted
  from SA outputs by `_extract_citations_from_sa_outputs()` (pure Python). The LLM is
  instructed to reproduce them verbatim. If the LLM drops them, deterministic reinsertion
  recovers them.
- **Does NOT call guideline APIs or perform retrieval.** There are no tool calls, no RAG
  lookups, no secondary LLM calls.
- **Does NOT re-run cross-validation or re-invoke SAs.** It reads a fully-assembled state
  produced by preceding graph nodes.

## Invariants
1. `MDTFinalReport` schema is always valid — `with_structured_output` enforces this via
   Pydantic validation before the result is accepted.
2. `claim_citations` is never fabricated — citations come exclusively from SA outputs.
3. `claim_citations` is never silently dropped — deterministic Python re-injects SA citations
   when the LLM omits them (`report_dict["claim_citations"] = citations`).
4. `final_report` is always a JSON string — serialised via `json.dumps(report_dict, indent=2)`.
5. `dissenting_opinions` is populated when any `conflict_record` has `escalated=True`; it is
   null only when no escalated conflicts exist.

## Upstream inputs
- `sa_outputs: List[Dict]` — collected by `call_specialist` nodes (parallel fan-in).
- `messages: List[BaseMessage]` — full MDT session context including SA outputs as messages
  and the debate summary (SystemMessage) if debate ran.
- `conflict_records: List[Dict]` — produced by `node_conflict_calculate`; used to detect
  `escalated=True` records and to trigger the dissenting_opinions module.

## Downstream consumers
- `node_evidence_audit` — reads `final_report` (str), parses `claim_citations` from it,
  and runs the EGR (Evidence Grading and Review) pipeline.
