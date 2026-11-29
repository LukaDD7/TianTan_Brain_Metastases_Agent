# Scripts: node_evidence_audit

This node contains no standalone scripts. The node function is defined in:

```
core/v9_orchestrator_graph.py :: node_evidence_audit(state: MDTState)
```

## SA configuration

The evidence-auditor SA configuration (model, system_prompt, tools) is
registered in:

```
core/sa_configs.py :: get_sa_config("evidence-auditor")
```

## Manual invocation (for debugging, requires API key)

```bash
cd /Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph
PYTHONPATH=. python -c "
from core.v9_orchestrator_graph import node_evidence_audit
import json

state = {
    'patient_input': '58yo female, NSCLC EGFR+ stage IV, 2 brain mets.',
    'final_report': json.dumps({
        'executive_summary': 'SRS recommended for 2 brain metastases.',
        'treatment_plan': 'Stereotactic radiosurgery per RTOG 9005 guidelines.',
        'confidence_assessment': {'overall': 'High', 'references': ['RTOG 9005', 'PMID 12345']},
        'follow_up_actions': ['MRI in 6 weeks', 'Systemic therapy review'],
    }),
}
result = node_evidence_audit(state)
print('EGR:', result['egr_score'])
print('Passed:', result['audit_passed'])
"
```
