# Latent / Deterministic Boundary: node_orchestrator_review

| Sub-step | Latent (LLM) | Deterministic (Python) | Justification |
|---|---|---|---|
| Extract SA citations before LLM call | | `_extract_citations_from_sa_outputs(sa_outputs)` | Citation collection is a pure structural traversal — no judgment needed |
| Build synthesis prompt | | Format string assembling context_text + citation_block | String formatting has no uncertainty |
| Select which SA output populates which module | LLM assigns SA content to the 9 modules | | SA outputs may partially overlap; synthesis judgment needed |
| Write coherent natural language per module | LLM synthesises SA prose into a single cohesive text per module | | Language synthesis is irreducibly latent |
| Decide module text when SA was not invoked | LLM follows instruction to write "Not assessed — <sa> SA not invoked at triage." | | Conditionally guided by prompt; still a latent step |
| Write dissenting_opinions text when escalated=True | LLM interprets conflict records and writes the dissent narrative | | Requires clinical understanding of why agents disagree |
| Parse / validate structured output | | `with_structured_output(MDTFinalReport)` Pydantic validation | Schema enforcement is deterministic |
| Re-inject citations if LLM dropped them | | `if not report_dict.get("claim_citations") and citations: report_dict["claim_citations"] = citations` | Safety net; must be deterministic and unconditional |
| JSON serialisation | | `json.dumps(report_dict, indent=2, ensure_ascii=False)` | Deterministic serialisation |
| Append AIMessage to messages | | `AIMessage(content=..., name="orchestrator")` construction and return dict | Deterministic state write |

## Key boundary rules

### Latent boundary: LLM scope
The LLM sees the entire `messages` history (including all SA AIMessages and the debate
SystemMessage) plus the citation block. Its only permitted output is a well-formed
`MDTFinalReport` Pydantic object. It must not be asked to make routing decisions, call
tools, or produce free text outside of the schema.

### Deterministic boundary: Python scope
All pre-processing (citation extraction, prompt assembly) and all post-processing (citation
reinsertion, JSON serialisation, message construction) are pure Python. These steps run
identically regardless of LLM output quality, providing a safety net for citation integrity.

### Why citation reinsertion is deterministic
The LLM is instructed to reproduce citations verbatim, but structured-output parsing may
truncate long lists. The deterministic fallback (`report_dict["claim_citations"] = citations`)
guarantees that the EGR auditor always receives the full citation set, even if the LLM
underperforms. This guard must never be made conditional on LLM output quality.

### Why the node must never become a deep agent
Turning `node_orchestrator_review` into a ReAct or tool-calling agent would:
1. Introduce non-deterministic loop counts, violating CLAUDE.md §5.3.
2. Allow the agent to call retrieval or guideline tools, injecting facts not in SA outputs.
3. Break the EGR citation chain — tool-sourced citations would not be in `claim_citations`.
