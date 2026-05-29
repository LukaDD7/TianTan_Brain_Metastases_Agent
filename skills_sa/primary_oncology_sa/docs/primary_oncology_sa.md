# Primary Oncology SA — Reference Documentation

## When to Use

The Primary Oncology SA is triggered for every MDT case that has a known or
suspected primary tumor.  Concretely, `triage_resolver.py` includes
`"primary-oncology-specialist"` in `stage_1_agents` whenever any of the
following conditions hold in `triage_flags`:

- `primary_tumor_known == True` (the most common trigger)
- `molecular_testing_indicated == True` (mutation status needs systemic context)
- `primary_tumor_type` is non-None and non-empty after LLM extraction

It runs in **Stage 1** of the LangGraph pipeline, in parallel with
`imaging-specialist` and `molecular-pathology-specialist`.  Stage 2
specialists (neurosurgery, radiation oncology, evidence auditor) may consume
the output of this SA via `MDTState["sa_outputs"]`.

If the primary tumor cannot be identified, the SA must output
`primary_tumor_type: "Unknown"` — this value is the upstream signal that
triggers the MDT's biopsy / Cancer of Unknown Primary (CUP) pathway.

---

## Contract Summary

| | Type | Notes |
|---|---|---|
| **Input** | `MDTState["patient_input"]: str` | Full clinical record text, passed as HumanMessage |
| **Input (hint)** | `MDTState["triage_flags"]["primary_tumor_type"]: Optional[str]` | Pre-extracted hint; SA may confirm or override |
| **Output** | `PrimaryOncologyOutput` (Pydantic v2) | Appended to `MDTState["sa_outputs"]` via `operator.add` |
| **Output key** | `{"agent": "primary-oncology-specialist", "output": PrimaryOncologyOutput.model_dump()}` | List entry format |

### PrimaryOncologyOutput Key Fields

| Field | Type | Description |
|---|---|---|
| `reasoning` | `str` | Chain-of-thought: history review, NCCN lookup, mutation interpretation |
| `primary_tumor_type` | `str` | NSCLC / SCLC / Breast / Melanoma / Unknown / etc. |
| `histology` | `Optional[str]` | Adenocarcinoma / Squamous / etc. |
| `systemic_control_status` | `Literal["controlled","stable","progressive","unknown"]` | Extracranial disease status |
| `kps_score` | `int` | Karnofsky Performance Status (0–100) |
| `has_targetable_mutation` | `bool` | Whether a high-penetrance targeted therapy exists |
| `cns_penetrance_level` | `Literal["high","medium","low","none"]` | Sourced from `cns_drug_db_skill` |
| `recommended_systemic_drug` | `Optional[str]` | Full drug name + dose (e.g. "Osimertinib 80mg QD") |
| `treatment_line` | `int` | Completed prior lines (0 = treatment-naive) |
| `oncology_citations` | `List[CitedClaim]` | Physical citations with `verified`, `source_agent` fields |
| `local_rejected_alternatives` | `List[str]` | Alternatives considered and rejected, with rationale |
| `kdp_votes` | `List[KDPVote]` | Oncology votes on systemic_therapy_class, treatment_urgency, molecular_testing_need, local_therapy_modality |
| `decision_confidence` | `float` (0–1, default 0.75) | Overall confidence in the recommendation |

---

## NCCN-First Protocol

The SA follows a strict three-tier evidence hierarchy, as defined in
`skills_sa/primary_oncology_sa/SKILL.md`:

### Tier 1: NCCN Guideline (mandatory first step)

Query the pre-parsed NCCN CNS guideline file at
`workspace/sandbox/NCCN_CNS.md` with a single targeted grep:

```bash
grep -i "nsclc\|lung" workspace/sandbox/NCCN_CNS.md \
  | grep -i "systemic\|therapy\|preferred\|regimen" \
  | head -20
```

The section marker `brain-mets-a` identifies the "Systemic Therapy for Brain
Metastases" chapter.  One grep call per query — no broad multi-pass scans.

### Tier 2: Curated Databases (deterministic tool calls)

Once the NCCN framework is established:

- `cns_drug_db_skill(drug_name)` — confirms BBB penetration rate before any
  CNS penetrance claim is written to the output.
- `oncokb_query_skill(gene, alteration, tumor_type)` — confirms therapeutic
  evidence level for any cited mutation.

### Tier 3: PubMed (fallback only)

`pubmed_search_skill(query, max_results)` is called only when NCCN has no
specific recommendation.  Follow the cascade:
1. Precise Boolean query first.
2. Simplified query if 0 results.
3. Mark `verified: false` and continue if both return 0 results.
Never retry an identical query.

---

## Example Invocation

The following shows how `call_specialist()` in the orchestrator invokes this SA:

```python
from core.sa_configs import get_sa_config

# Retrieve the registered config (name, system_prompt, response_format, skills)
sa_config = get_sa_config("primary-oncology-specialist")

# deepagents creates the deep agent subgraph
from deepagents import create_deep_agent
from langchain_core.messages import HumanMessage

agent = create_deep_agent(**sa_config)

patient_record = """
58-year-old female. NSCLC adenocarcinoma, EGFR L858R.
2 brain metastases. Treatment-naive. KPS 80.
"""

response = agent.invoke({
    "messages": [HumanMessage(content=f"Please analyze this patient record:\n{patient_record}")]
})

# The output is a PrimaryOncologyOutput embedded in the agent's last message
# The orchestrator unpacks it as:
output_dict = {
    "agent": "primary-oncology-specialist",
    "output": response  # already parsed as PrimaryOncologyOutput.model_dump()
}
```

When running the full pipeline:

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python core/v9_orchestrator_graph.py
```

---

## Known Limits

1. **CNS penetrance DB coverage**: `cns_drug_db_skill` covers approved systemic
   agents and major investigational TKIs.  Novel or off-label drugs may return
   "not found" — annotate with `[需专家复核]` and set `cns_penetrance_level`
   based on drug class if applicable.

2. **NCCN file path dependency**: The pre-parsed file
   `workspace/sandbox/NCCN_CNS.md` must exist.  If it is absent or outdated,
   the NCCN lookup will return no results and the SA will fall through to
   PubMed.  Regenerate the file from the NCCN PDF when the guideline version
   changes.

3. **PubMed fallback rate limits**: The PubMed E-utilities API enforces 3
   requests/second without an API key (10/second with key).  Batch parallel
   drug CNS queries to avoid hitting the limit mid-workflow.

4. **Treatment line semantic (v8.2.5)**: `treatment_line` counts *completed*
   prior lines, not the line the SA is recommending.  Misreading this field
   as "the next line" is a known source of conflict with the conflict calculator.

5. **LLM histology interpretation accuracy**: The SA infers histology from
   free-text pathology notes.  Unusual phrasings (e.g. "poorly differentiated
   carcinoma NOS") may yield `histology: null` — this is expected; it does not
   block output.

6. **Unknown primary / CUP**: When `primary_tumor_type: "Unknown"`, the SA
   cannot recommend a targeted therapy.  `has_targetable_mutation` will be
   `false` and `recommended_systemic_drug` will be `null`.  The neurosurgery SA
   will interpret this as a trigger for surgical biopsy.

---

## Test Evidence

### Unit Tests (no LLM required)

```bash
cd /path/to/TiantanBM_Agent_V9_LangGraph
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest \
  skills_sa/primary_oncology_sa/tests/unit/test_primary_oncology_sa.py \
  -v
```

Expected: all tests pass.  Tests cover:
- `PrimaryOncologyOutput` schema validation with real field values
- `KDPVote` field validation (valid/invalid literals and ranges)
- SKILL.md YAML frontmatter structure (name, description, allowed_tools)
- SKILL.md body section presence (Latent vs. Deterministic, 核心职责, 航道限制, etc.)

### Integration Test (real LLM, requires API key)

```bash
cd /path/to/TiantanBM_Agent_V9_LangGraph
OPENAI_API_KEY=<your-key> PYTHONPATH=. \
  /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest \
  skills_sa/primary_oncology_sa/tests/integration/test_primary_oncology_sa_e2e.py \
  -v
```

The test uses `with_structured_output(PrimaryOncologyOutput)` against the
NSCLC/EGFR L858R scenario and asserts: non-None `primary_tumor_type`,
osimertinib recommendation, `has_targetable_mutation=True`,
`cns_penetrance_level="high"`, and at least one `KDPVote`.

Automatically skipped if neither `OPENAI_API_KEY` nor `ANTHROPIC_API_KEY` is set.

## Test Evidence

```
.................................                                        [100%]
33 passed in 0.07s
```
