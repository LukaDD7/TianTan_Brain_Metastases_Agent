# node_evidence_audit

## Phase 2 role

`node_evidence_audit` is the Phase 2 quality gate that independently verifies
whether the draft MDT report produced by `node_orchestrator_review` is
adequately evidence-graded. It invokes the evidence-auditor specialist agent
(deep agent) to enumerate all clinical claims, check each against its cited
evidence, and compute the Evidence Grading Rate (EGR). The result is stored in
MDTState and consumed by Phase 3 `node_gate_1`.

## EGR threshold

```
EGR_THRESHOLD = 0.85
```

A final_report must achieve EGR >= 0.85 to pass Gate 1. Reports that rely on
unsupported claims, expert opinion only, or inconsistent citation will score
below this threshold and block submission.

## Deep agent invocation pattern

```python
sa_config = get_sa_config("evidence-auditor")   # from core/sa_configs.py
agent = create_deep_agent(**sa_config)           # deepagents package
response = agent.invoke({"messages": [HumanMessage(content=audit_input)]})
```

`audit_input` is composed as:
```
PATIENT RECORD:
{patient_input}

DRAFT MDT REPORT TO AUDIT:
{final_report}
```

The auditor SA uses its own internal tools (literature search, citation
checker) and returns a structured AuditorOutput with an `egr_score` field.

## Fallback to direct LLM call

When the `deepagents` package is not installed (`_DEEPAGENTS_AVAILABLE = False`),
the node falls back to invoking the evidence-auditor model directly:

```python
llm = sa_config["model"]
resp = llm.invoke([
    SystemMessage(content=sa_config["system_prompt"]),
    HumanMessage(content=audit_input),
])
# Regex-parse first JSON block from response
```

This fallback still has to return the required structured audit. Tool-reading
text or a bare score without the required findings is `incomplete`, not EGR=0.

## Known limits

1. **EGR granularity**: Legacy report-level scores can hide one unsupported
   critical claim among supported claims. Handoff v1 instead audits every active
   claim and derives EGR/SCR from those per-claim judgments.
2. **Fallback quality**: The direct LLM fallback does not perform citation
   retrieval — it relies solely on the model's training knowledge. EGR scores
   from the fallback path are less reliable.
3. **SA call failure**: If both deep-agent and direct LLM calls fail (network
   error, quota), the audit is `incomplete`, `egr_score` is null, and
   `audit_passed` is False, blocking submission without misrepresenting an
   execution failure as zero grounded evidence. The error is captured in
   `audit_result["_error"]` and `audit_result["audit_execution_error"]`.
4. **audit_passed semantics**: Both `node_evidence_audit` and `node_gate_1`
   use the same deterministic audit-quality rule. EGR must be >= 0.85,
   `support_consistency_rate` must be >= 0.85 when present, and auditor
   `pass_threshold` must not be `false`.

## Test Evidence

Run unit tests with:
```
cd /Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph
PYTHONPATH=. python -m pytest nodes/node_evidence_audit/tests/unit/ -v
```

Run integration test (requires LLM API key):
```
PYTHONPATH=. python -m pytest nodes/node_evidence_audit/tests/integration/ -v
```

## Test Evidence

```
.....                                                                    [100%]
5 passed in 1.15s
```
