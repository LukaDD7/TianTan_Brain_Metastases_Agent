"""
skills_sa/imaging_sa/contracts/state.py

Documents the imaging_sa's reads and writes against MDTState.
This module is declarative documentation — the actual state type is defined
in core/v9_state.py.  Import this only for contract verification or testing.
"""

from typing import Any, Dict

# ─── State Reads ────────────────────────────────────────────────────────────
#
# The imaging SA reads ONE field from MDTState:
#
#   patient_input: Dict[str, Any]
#       Keys consumed:
#         - "patient_text" (str)  — the raw imaging report / clinical narrative
#         - "pdf_path" (str|None) — optional path to MRI/CT report PDF
#
#   This value is passed directly by dispatch_stage_1 as AgentCallState:
#       Send("call_specialist_stage_1", {"agent_name": "imaging-specialist",
#                                         "patient_input": state["patient_input"]})

STATE_READS = ["patient_input"]

# ─── State Writes ───────────────────────────────────────────────────────────
#
# The imaging SA appends ONE entry to MDTState["sa_outputs"] via the
# operator.add reducer (safe parallel write — no race conditions):
#
#   sa_outputs: List[Dict[str, Any]]
#       Each entry shape:
#         {
#             "agent": "imaging-specialist",
#             "output": <ImagingOutput.model_dump()>
#         }
#
#   The orchestrator's call_specialist() node writes this after the SA returns.

STATE_WRITES = ["sa_outputs"]

# ─── Reducer Contract ────────────────────────────────────────────────────────
#
# sa_outputs uses operator.add (list concatenation).
# Multiple Stage-1 SAs (imaging, molecular-pathology, primary-oncology) may
# write concurrently — the reducer ensures safe aggregation.
#
# No other MDTState fields are written by the imaging SA.
# In particular, the imaging SA does NOT write to:
#   - triage_flags  (written by node_triage, read-only for SAs)
#   - stage_1_agents / stage_2_agents (routing state, owned by node_triage)
#   - messages (only the orchestrator and debate node write to messages)


def make_sa_output_entry(imaging_output_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Convenience builder for the sa_outputs entry shape.

    Usage in call_specialist() after imaging SA returns:
        entry = make_sa_output_entry(result.model_dump())
        return {"sa_outputs": [entry]}
    """
    return {
        "agent": "imaging-specialist",
        "output": imaging_output_dict,
    }
