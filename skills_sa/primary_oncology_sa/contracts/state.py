"""
contracts/state.py — MDTState interface for the Primary Oncology SA.

Documents which fields of MDTState this SA reads and which it writes.
This file is documentation-only; it does not define a new class.
The canonical state definition is core/v9_state.py.

=============================================================================
READS (inputs consumed from MDTState)
=============================================================================

    MDTState["patient_input"] : str
        The raw clinical record text.  Passed to this SA as the HumanMessage
        content by call_specialist() in core/v9_orchestrator_graph.py.
        This is the sole input the SA may read from state during Stage 1.

    MDTState["triage_flags"] : dict
        Populated by node_triage before Stage 1 dispatches.
        The primary oncology SA is dispatched when the triage resolver has
        identified a known primary tumor:
            triage_flags["primary_tumor_known"] == True
        The triage flag dict may also contain pre-extracted hints such as
        "primary_tumor_type" that the SA can use as a starting point.

=============================================================================
WRITES (outputs appended to MDTState)
=============================================================================

    MDTState["sa_outputs"] : List[dict]
        Accumulates outputs from all SAs via operator.add reducer.
        This SA appends exactly one dict per invocation:

            {
                "agent": "primary-oncology-specialist",
                "output": PrimaryOncologyOutput.model_dump()
            }

        The operator.add reducer guarantees that concurrent Stage 1 SA
        invocations never overwrite each other — each SA appends its own
        entry independently.

=============================================================================
DOES NOT TOUCH
=============================================================================

    MDTState["messages"]      — orchestrator-level message log; SA reads messages
                                 but must not write to this list directly.
    MDTState["stage_1_agents"]  — set by triage resolver; SA is read-only here.
    MDTState["stage_2_agents"]  — same.
    MDTState["conflict_score"]  — computed post-Stage-2 by conflict_calculator.
    MDTState["final_report"]    — written by node_orchestrator_review.

=============================================================================
OPERATOR.ADD REDUCER — SAFETY NOTE
=============================================================================

Because MDTState["sa_outputs"] uses operator.add (list concatenation) as its
reducer, the Primary Oncology SA MUST return its result as a dict wrapped in a
one-element list:

    return {
        "sa_outputs": [
            {
                "agent": "primary-oncology-specialist",
                "output": primary_oncology_output.model_dump(),
            }
        ]
    }

Returning a bare dict (not wrapped in a list) will raise a TypeError at the
LangGraph aggregation node.  See core/v9_state.py for the annotated field
definition.
"""
