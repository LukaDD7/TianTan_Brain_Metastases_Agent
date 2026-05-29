# Tool / API Surface: node_orchestrator_review

`node_orchestrator_review` makes exactly **one LLM call** and uses **no external tools**.
There is no tool-calling, no RAG retrieval, and no guideline API access.

## Internal Python API

| Function / Class | Location | Purpose |
|---|---|---|
| `get_brain_client_langchain()` | `utils/llm_factory.py:89` | Returns the Azure OpenAI client (GPT-4o / brain model). Used as the synthesis LLM. |
| `MDTFinalReport` | `core/v9_orchestrator_graph.py:110` | Pydantic model for the 9-module structured report. Passed to `llm.with_structured_output()`. |
| `_extract_citations_from_sa_outputs(sa_outputs)` | `core/v9_orchestrator_graph.py:513` | Pure Python citation collector. Traverses SA output dicts for `imaging_citations`, `oncology_citations`, `radiation_citations`, `molecular_citations`, `audit_findings`. Returns `List[Dict]` with keys: claim, citation, evidence_level, source_agent, verified. |
| `node_orchestrator_review(state)` | `core/v9_orchestrator_graph.py:543` | Main node entrypoint. Reads state, calls LLM, reinserts citations, serialises report. |

## LLM call details

- **LLM factory**: `get_brain_client_langchain()` → Azure OpenAI (brain/GPT-4o tier)
- **Structured output**: `llm.with_structured_output(MDTFinalReport)`
- **Call pattern**: `structured_llm.invoke([SystemMessage(...), HumanMessage(...)])`
- **System prompt**: inlined synthesis prompt (not from SKILL.md — intentional for SYNTHESIS-ONLY nodes)
- **Human prompt**: "Generate the final 9-module MDT report. Populate every module from the SA outputs above. Populate claim_citations verbatim from the SA citations listed."
- **Max LLM calls**: exactly 1 (hard constraint per CLAUDE.md §5.3)
- **No retries**: if the structured output call fails, the exception propagates to the graph

## Citation extraction: `_extract_citations_from_sa_outputs`

Traverses these SA output fields to collect citations:
```
imaging_citations      — from imaging-specialist SA
oncology_citations     — from primary-oncology SA
radiation_citations    — from radiation-oncology SA
molecular_citations    — from molecular-pathology SA
audit_findings         — from evidence-auditor SA (if present)
```

Each collected citation dict has:
```python
{
    "claim":          str,   # The clinical claim text
    "citation":       str,   # PMID, guideline ref, or OncoKB entry
    "evidence_level": str,   # "Level 1" / "Level 2" / "Level 3" / "Level 4"
    "source_agent":   str,   # e.g. "imaging-specialist"
    "verified":       bool,  # SA self-verification flag
}
```

## Why no guideline tools

The orchestrator's role is SYNTHESIS ONLY. Adding retrieval tools would allow the LLM
to introduce clinical facts not present in SA outputs, violating the synthesis invariant
(CLAUDE.md §5.3 and node problem.md Anti-goals). Guideline access is the exclusive domain
of the individual SA deep agents, which ran in Phase 1.
