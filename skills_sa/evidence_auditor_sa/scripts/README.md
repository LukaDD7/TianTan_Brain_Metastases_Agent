# scripts/ — evidence_auditor_sa

This directory is intentionally sparse. No standalone execution scripts are required for `evidence_auditor_sa` — all invocation flows through the LangGraph `node_evidence_audit` node.

## Key References

### SA Configuration
The SA is registered in `core/sa_configs.py`. To retrieve the config:

```python
from core.sa_configs import get_sa_config

config = get_sa_config("evidence-auditor")
# config.agent_name == "evidence-auditor"
# config.output_schema == AuditorOutput
# config.system_prompt == AUDITOR_SYSTEM_PROMPT
```

### node_evidence_audit
The LangGraph Phase 2 node that invokes this SA is `node_evidence_audit` in `core/v9_orchestrator_graph.py`. It:
1. Reads `MDTState.final_report` (from `node_orchestrator_review`) and `MDTState.patient_input`.
2. Builds the `AuditInput` contract (see `contracts/input.py`).
3. Invokes the compiled subgraph with `with_structured_output(AuditorOutput)`.
4. Deterministically computes `audit_passed` using `EGR_THRESHOLD = 0.85`.
5. Writes `audit_result`, `egr_score`, and `audit_passed` to MDTState.

### SKILL.md
The system prompt for this SA is embedded in `skills_sa/evidence_auditor_sa/SKILL.md`. The frontmatter `allowed_tools` field governs which tools the subagent runtime exposes: `["pubmed_search_skill", "pdf-inspector"]`.

### EGR Threshold Constant
```python
# Defined in node_evidence_audit:
EGR_THRESHOLD = 0.85
```

### Running Tests
```bash
# Unit tests (no LLM, no API key required)
PYTHONPATH=. pytest skills_sa/evidence_auditor_sa/tests/unit/ -v

# Integration tests (requires ANTHROPIC_API_KEY)
PYTHONPATH=. pytest skills_sa/evidence_auditor_sa/tests/integration/ -v
```
