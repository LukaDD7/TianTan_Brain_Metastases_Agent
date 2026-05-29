# Node Spec: node_orchestrator_review

## Purpose
Draft the final 9-module MDT report by synthesizing all SA outputs and debate
outcomes into a single structured `MDTFinalReport` object. SYNTHESIS ONLY.

## State reads
- `messages: List[BaseMessage]` — full MDT session history; assembled into `context_text`
  for the synthesis prompt
- `sa_outputs: List[Dict]` — SA output records; traversed by `_extract_citations_from_sa_outputs()`
- `conflict_records: List[Dict]` — used to detect `escalated=True` records (triggers
  dissenting_opinions module); passed as part of context_text via messages

## State writes
- `final_report: str` — JSON-serialised `MDTFinalReport` (always valid JSON)
- `messages: List[BaseMessage]` — appends one `AIMessage(content="# MDT Draft Report\n<json>", name="orchestrator")`

## External API calls
**None beyond the single LLM call.** No HTTP requests, no database access, no file I/O.

## CLAUDE.md §5.3 constraint
> `node_orchestrator_review` (MDT report) = **single LLM call** + `with_structured_output(MDTFinalReport)`;
> forbidden from being encapsulated as a deep agent.

This means:
- Exactly 1 call to `structured_llm.invoke(...)`.
- No loop retries within the node.
- No tool-calling (ReAct) pattern.
- No sub-invocations of other agents or sub-graphs.

## Execution flow

```
1. context_messages = state.get("messages", [])
2. sa_outputs       = state.get("sa_outputs", [])
3. citations        = _extract_citations_from_sa_outputs(sa_outputs)   # deterministic
4. llm              = get_brain_client_langchain()
5. structured_llm   = llm.with_structured_output(MDTFinalReport)
6. context_text     = join(m.content for m in context_messages)        # deterministic
7. synthesis_prompt = assemble(context_text, citation_block)           # deterministic
8. report           = structured_llm.invoke([SystemMessage, HumanMessage])  # 1 LLM call
9. report_dict      = report.model_dump()
10. if not report_dict["claim_citations"] and citations:
        report_dict["claim_citations"] = citations                     # deterministic reinsertion
11. report_json     = json.dumps(report_dict, indent=2)                # deterministic
12. msg             = AIMessage(content=f"# MDT Draft Report\n{report_json}", name="orchestrator")
13. return {"final_report": report_json, "messages": [msg]}
```

## Reducers
- `final_report`: last-writer-wins (sole writer at this graph position)
- `messages`: `add_messages` (append-only with deduplication)

## Graph edges
- **In**: `node_debate` (unconditional) OR `aggregate_phase_1_5` (via `route_after_phase_1_5`
  when `conflicts_detected == 0` — debate is bypassed)
- **Out**: `node_evidence_audit` (unconditional)

```
node_debate ──────────────────────────┐
                                      ▼
aggregate_phase_1_5 ──(0 conflicts)──▶ node_orchestrator_review ──▶ node_evidence_audit
```

## Schema: MDTFinalReport (9 modules + cross-cutting fields)

| Field | Module | Source SA |
|---|---|---|
| `patient_summary` | 1 | patient_input / triage |
| `imaging_assessment` | 2 | imaging-specialist |
| `primary_tumor_assessment` | 3 | primary-oncology |
| `molecular_profile` | 4 | molecular-pathology |
| `surgical_assessment` | 5 | neurosurgery |
| `radiation_plan` | 6 | radiation-oncology |
| `systemic_therapy_recommendation` | 7 | primary-oncology |
| `mdt_consensus` | 8a | aggregated from KDP votes |
| `dissenting_opinions` | 8b | required if `escalated=True`; null otherwise |
| `follow_up_protocol` | 9 | any SA reporting follow-up |
| `overall_confidence` | cross | synthesised from Kendall's W + EGR if available |
| `claim_citations` | cross | extracted from SA outputs; never fabricated |
