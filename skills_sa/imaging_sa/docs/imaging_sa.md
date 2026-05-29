# imaging_sa

## When to Use

Use `imaging_sa` when the TiantanBM MDT pipeline receives a patient record involving
suspected or confirmed brain metastases and needs objective geometric measurements from
the imaging report before downstream surgical or radiation specialists can act.

The imaging SA is **always dispatched** as part of Stage 1 — `triage_resolver.py`
unconditionally adds `"imaging-specialist"` to `stage_1_agents` for every patient
routed through the MDT (because all patients reaching the MDT have brain metastasis
as the primary concern). It runs in parallel with `primary-oncology-specialist` and
`molecular-pathology-specialist` during Stage 1.

Do NOT use `imaging_sa` for:
- Recommending or evaluating treatment options (that is the role of `neurosurgery-specialist`, `radiation-oncology-specialist`, or `primary-oncology-specialist`)
- Routing or dispatching other agents (handled deterministically by `triage_resolver.py`)
- Interpreting systemic disease burden or molecular markers

## Contract Summary

**Input** (`PatientInput` from `MDTState["patient_input"]`):

| Field | Type | Required | Description |
|---|---|---|---|
| `patient_text` | `str` | Yes | Raw imaging report text or clinical narrative (Chinese or English) |
| `pdf_path` | `Optional[str]` | No | Path to MRI/CT report PDF; used only when text is absent or ambiguous |

**Output** (`ImagingOutput`, appended to `MDTState["sa_outputs"]`):

| Field | Type | Description |
|---|---|---|
| `reasoning` | `str` | Step-by-step extraction rationale (required first) |
| `max_diameter_cm` | `float` | Largest lesion diameter in centimetres |
| `lesion_count` | `int` | Total number of brain lesions |
| `midline_shift` | `bool` | Whether any midline shift is present |
| `mass_effect_level` | `Literal["none","mild","moderate","severe"]` | Degree of mass effect |
| `hydrocephalus` | `bool` | Whether hydrocephalus is present |
| `is_eloquent_area` | `bool` | Whether lesion involves eloquent cortex |
| `location_details` | `str` | Concise anatomical description (≤50 chars) |
| `edema_index` | `float` | Edema radius / lesion radius ratio |
| `hemorrhage_present` | `bool` | Whether hemorrhage signal is present |
| `imaging_citations` | `List[CitedClaim]` | Self-verified evidence citations |
| `local_rejected_alternatives` | `List[str]` | Alternative diagnoses considered and excluded |
| `kdp_votes` | `List[KDPVote]` | Votes on `local_therapy_modality`, `surgery_indication`, `treatment_urgency` |
| `decision_confidence` | `float` | Overall confidence in imaging assessment [0.0–1.0] |

**State write shape** in `MDTState["sa_outputs"]`:
```python
{"agent": "imaging-specialist", "output": imaging_output.model_dump()}
```

## Key Constraints

1. **No treatment recommendations** — the imaging SA outputs measurements only. Any language suggesting "建议手术" or "建议放疗" is a lane violation.
2. **Tool call budget** — maximum 25 tool calls total; maximum 3 `analyze_image` sub-calls within `pdf-inspector`.
3. **Stop-on-complete** — once `max_diameter_cm`, `lesion_count`, and `midline_shift` are all found, output immediately.
4. **Text-first** — always extract from `patient_text` before invoking `pdf-inspector`.
5. **Schema termination** — must exit via the `ImagingOutput` schema tool, never via plain text or shell commands.
6. **Skill lane** — only `pdf-inspector` is available. No `pubmed-search`, no `oncokb-lookup`, no code execution.

## Example Invocation via `sa_configs.get_sa_config`

```python
import sys
sys.path.insert(0, "/path/to/TiantanBM_Agent_V9_LangGraph")

from core.sa_configs import get_sa_config
import deepagents

# Retrieve the imaging-specialist config
config = get_sa_config("imaging-specialist")

# Build the deep agent
imaging_agent = deepagents.create_deep_agent(**config)

# Patient input
patient_input = {
    "patient_text": (
        "头颅增强MRI示右侧顶叶4.2cm环形强化占位，"
        "中线左偏6mm，周围大片水肿。单发病灶。"
    ),
    "pdf_path": None,
}

# Invoke
result = imaging_agent.invoke(patient_input)
# result is an ImagingOutput instance
print(f"Max diameter: {result.max_diameter_cm}cm")
print(f"Lesion count: {result.lesion_count}")
print(f"Midline shift: {result.midline_shift}")
```

## Integration in the Orchestrator Graph

The imaging SA is dispatched via `dispatch_stage_1` in `core/v9_orchestrator_graph.py`:

```python
# In v9_orchestrator_graph.py
def dispatch_stage_1(state: MDTState) -> List[Send]:
    return [
        Send("call_specialist_stage_1", {"agent_name": a, "patient_input": state["patient_input"]})
        for a in state.get("stage_1_agents", [])
    ]
```

`"imaging-specialist"` is always in `stage_1_agents` because `triage_resolver.py`
adds it unconditionally (line 14: `agents.add("imaging-specialist")`).

## Known Limits

- **Ambiguous lesion counts**: When a report uses vague language like "多发散在转移" without enumeration, the LLM must estimate. The estimate is documented in `reasoning` and `local_rejected_alternatives`.
- **Unit conversion**: Reports sometimes mix mm and cm. The SA is instructed to normalize to cm, but this is a latent step — downstream consumers should treat `max_diameter_cm` as approximate if the report quality is low.
- **Edema index**: When the report does not explicitly state edema dimensions, `edema_index` defaults to `1.0` with a note in `reasoning`. This is a known approximation, not an error.
- **KDP vote scope**: The imaging SA only votes on `local_therapy_modality`, `surgery_indication`, and `treatment_urgency`. It does NOT vote on `systemic_therapy_class` or `molecular_testing_need` — those are outside its evidence base.
- **No real-time imaging access**: The SA reads text and PDFs only. It cannot access PACS systems, DICOM files, or live MRI sequences.
- **System prompt source**: `core/sa_configs.py` reads the system prompt body from `skills_sa/imaging_sa/SKILL.md`. The legacy `agents/imaging_prompt.py` has been archived under `archive/v8_legacy/agents/`.

## Test Evidence

Run the following commands from the project root to generate test evidence:

```bash
# Unit tests (no API key required)
PYTHONPATH=. python -m pytest skills_sa/imaging_sa/tests/unit/test_imaging_sa.py -v

# Integration tests (requires LLM API key in environment)
PYTHONPATH=. python -m pytest skills_sa/imaging_sa/tests/integration/test_imaging_sa_e2e.py -v
```

Paste pytest output here after running:

```
[PASTE UNIT TEST OUTPUT HERE]

[PASTE INTEGRATION TEST OUTPUT HERE]
```

## Test Evidence

```
.....................                                                    [100%]
21 passed in 0.06s
```
