# scripts/ — molecular_pathology_sa

This directory is intentionally sparse. No standalone execution scripts are required for `molecular_pathology_sa` — all invocation flows through the LangGraph orchestration pipeline.

## Key References

### SA Configuration
The SA is registered in `core/sa_configs.py`. To retrieve the config:

```python
from core.sa_configs import get_sa_config

config = get_sa_config("molecular-pathology")
# config.agent_name == "molecular-pathology-specialist"
# config.output_schema == MolecularOutput
# config.system_prompt == MOLECULAR_PATHOLOGY_SYSTEM_PROMPT
```

### call_specialist Node Helper
The LangGraph node that invokes this SA is `call_specialist` (or its equivalent in `core/v9_orchestrator_graph.py`). It:
1. Reads `MDTState.patient_input` (and `ngs_report_text` if present).
2. Builds the `PatientInput` contract (see `contracts/input.py`).
3. Invokes the compiled subgraph with `with_structured_output(MolecularOutput)`.
4. Appends the `MolecularOutput` dict to `MDTState.sa_outputs` via `operator.add`.

### SKILL.md
The system prompt for this SA is embedded in `skills_sa/molecular_pathology_sa/SKILL.md` (the frontmatter `allowed_tools` field governs which tools the subagent runtime exposes).

### Running Tests
```bash
# Unit tests (no LLM, no API key required)
PYTHONPATH=. pytest skills_sa/molecular_pathology_sa/tests/unit/ -v

# Integration tests (requires ANTHROPIC_API_KEY)
PYTHONPATH=. pytest skills_sa/molecular_pathology_sa/tests/integration/ -v
```
