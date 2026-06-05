# Registration & Integration: primary_oncology_sa

## 1. SA Config Registration in `core/sa_configs.py`

The primary oncology SA is registered via `_register_all()` in `core/sa_configs.py`.
The exact entry in the `specs` list is:

```python
(
    "primary-oncology-specialist",
    (
        "Primary oncology specialist. Assesses primary tumor status, histology, "
        "and CNS drug penetrance. MUST identify primary tumor type and targetable "
        "mutations. MUST output PrimaryOncologyOutput JSON."
    ),
    _load_skill_md_prompt("primary_oncology_sa"),
    PrimaryOncologyOutput,            # imported from schemas/v6_expert_schemas.py
    "primary-oncology",               # skills_subdir → skills/_agent_sources/primary-oncology/
),
```

`_build_sa_config()` converts this tuple into a dict that is compatible with
`deepagents.create_deep_agent(**config)`:

```python
{
    "name": "primary-oncology-specialist",
    "description": "Primary oncology specialist. Assesses primary tumor status ...",
    "system_prompt": _load_skill_md_prompt("primary_oncology_sa"),
    "response_format": make_tool_strategy(PrimaryOncologyOutput),
    "model": get_subagent_client_langchain(),
    "skills": [
        "/abs/path/to/skills/_agent_sources/primary-oncology/"
    ],
}
```

Retrieve this config programmatically:

```python
from core.sa_configs import get_sa_config
config = get_sa_config("primary-oncology-specialist")
```

---

## 2. Dispatch via `dispatch_stage_1` in `core/v9_orchestrator_graph.py`

The primary oncology SA is dispatched during Stage 1 of the LangGraph pipeline.
The dispatch condition is embedded in `node_triage()`:

```python
# core/v9_orchestrator_graph.py — line 114
stage_1 = [a for a in all_agents if "imaging" in a or "pathology" in a or "primary-oncology" in a]
```

"primary-oncology" in the agent name is the selector.  `triage_resolver.py`
includes `"primary-oncology-specialist"` in `all_agents` when
`primary_tumor_known == True` in the extracted `TriageIndicators`.

Stage 1 SAs are dispatched via `Send()`:

```python
# core/v9_orchestrator_graph.py — dispatch_stage_1
def dispatch_stage_1(state: MDTState) -> List[Send]:
    return [
        Send("call_specialist_stage_1", {
            "agent_name": a,
            "patient_input": state["patient_input"],
        })
        for a in state["stage_1_agents"]
    ]
```

`call_specialist()` then invokes the deep agent:

```python
# core/v9_orchestrator_graph.py — call_specialist
sa_config = get_sa_config(state["agent_name"])  # "primary-oncology-specialist"
agent_instance = create_deep_agent(**sa_config)
response = agent_instance.invoke({
    "messages": [HumanMessage(content=f"Please analyze this patient record:\n{patient_input}")]
})
```

---

## 3. Skills Mounted

Only the skills under `skills/_agent_sources/primary-oncology/` are visible to
this SA.  The `skills_subdir="primary-oncology"` argument in `sa_configs.py`
sets `skills=[skills_path]`, which the deepagents SDK uses as the skill search
path.  No other specialist's skills are accessible.

```
skills/_agent_sources/primary-oncology/
    cns-drug-db/
        SKILL.md       →  cns_drug_db_skill
                          query CNS penetrance: cns_drug_db_skill(drug_name: str)
                          returns: {"penetrance_rate": float, "bbb_classification": str}
    oncokb-query/
        SKILL.md       →  oncokb_query_skill
                          query mutation evidence: oncokb_query_skill(gene, alteration, tumor_type)
                          returns: {"evidence_level": str, "therapeutic_implications": str}
    pubmed-search/
        SKILL.md       →  pubmed_search_skill
                          fallback/fanout search:
                          pubmed_search_skill(queries: list[str], max_results_per_query: int)
                          returns deduped PMIDs, abstracts, rank metadata
```

---

## 4. State Flow

```
MDTState["patient_input"]   →  HumanMessage  →  call_specialist()
                                                     ↓
                                          create_deep_agent(
                                              skills=["skills/_agent_sources/primary-oncology/"]
                                          )
                                                     ↓
                                          PrimaryOncologyOutput (structured output)
                                                     ↓
MDTState["sa_outputs"]  ←  operator.add ←  [{"agent": "primary-oncology-specialist",
                                              "output": output.model_dump()}]
```

`operator.add` on `sa_outputs` means the primary oncology result is appended
without overwriting the concurrent imaging or pathology results.

---

## 5. Prompt Source of Truth

`skills_sa/primary_oncology_sa/SKILL.md` is the canonical system prompt source.
`core/sa_configs.py` loads the SKILL.md body via `_load_skill_md_prompt()`.
The old `agents/primary_oncology_prompt.py` module has been archived under
`archive/v8_legacy/agents/` and must not be imported by V9 runtime code.
