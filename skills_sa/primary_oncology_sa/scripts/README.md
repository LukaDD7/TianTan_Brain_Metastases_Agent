# scripts/README.md — Primary Oncology SA

## There Is No Standalone Script

The Primary Oncology SA is **not invoked from the command line**.
It runs exclusively as a deep-agent subgraph inside the V9 LangGraph orchestrator.

## How It Is Invoked

### 1. SA Config Registration

The SA is registered in `core/sa_configs.py` via `_register_all()`:

```python
# core/sa_configs.py (excerpt)
(
    "primary-oncology-specialist",
    (
        "Primary oncology specialist. Assesses primary tumor status, histology, "
        "and CNS drug penetrance. MUST identify primary tumor type and targetable "
        "mutations. MUST output PrimaryOncologyOutput JSON."
    ),
    _load_skill_md_prompt("primary_oncology_sa"),
    PrimaryOncologyOutput,
    "primary-oncology",          # skills_subdir → skills/_agent_sources/primary-oncology/
),
```

`get_sa_config("primary-oncology-specialist")` returns a dict suitable for
`deepagents.create_deep_agent(**config)`.

### 2. Orchestrator Dispatch

The SA is dispatched during **Stage 1** of the LangGraph pipeline, in parallel
with `imaging-specialist` and `molecular-pathology-specialist`:

```python
# core/v9_orchestrator_graph.py (excerpt)
def dispatch_stage_1(state: MDTState) -> List[Send]:
    # primary-oncology is always in stage_1 (see line 114)
    return [
        Send("call_specialist_stage_1", {"agent_name": a, "patient_input": state["patient_input"]})
        for a in state["stage_1_agents"]
    ]
```

The actual deep-agent execution happens inside `call_specialist()`:

```python
# core/v9_orchestrator_graph.py (excerpt)
def call_specialist(state: AgentCallState):
    sa_config = get_sa_config(state["agent_name"])  # "primary-oncology-specialist"
    agent_instance = create_deep_agent(**sa_config)
    response = agent_instance.invoke({
        "messages": [HumanMessage(content=f"Please analyze this patient record:\n{patient_input}")]
    })
```

### 3. Triage Trigger Condition

The primary-oncology-specialist is included in `stage_1_agents` when the triage
resolver identifies a known primary tumor:

```python
# core/v9_orchestrator_graph.py (line 114)
stage_1 = [a for a in all_agents if "imaging" in a or "pathology" in a or "primary-oncology" in a]
```

The triage flag `primary_tumor_known == True` in `triage_flags` is the upstream
signal that causes `triage_resolver.py` to include this SA.

## Running the Full Orchestrator

To run the complete MDT pipeline (which includes this SA):

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python core/v9_orchestrator_graph.py
```

Run from the project root (`TiantanBM_Agent_V9_LangGraph/`) with the `tiantan_mac`
conda environment active.

## Tool Skill Files

The SA's three allowed tools live under:

```
skills/_agent_sources/primary-oncology/
    cns-drug-db/SKILL.md       → cns_drug_db_skill
    oncokb-query/SKILL.md      → oncokb_query_skill
    pubmed-search/SKILL.md     → pubmed_search_skill
```

The `skills_subdir="primary-oncology"` argument in `sa_configs.py` ensures that
only these three skills are mounted for this SA — other specialists' tools are
not visible, enforcing skill-lane isolation.
