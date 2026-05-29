"""Unit tests for core/v9_state.py — reducer behavior, no LLM."""
import operator
from typing import List, Dict, Any
import pytest


class TestMDTStateReducers:
    def test_sa_outputs_reducer_appends(self):
        """operator.add reducer: sa_outputs from parallel nodes append correctly."""
        existing = [{"agent": "imaging", "output": {"lesions": 1}}]
        new_item = [{"agent": "neurosurgery", "output": {"surgery_feasible": True}}]
        merged = operator.add(existing, new_item)
        assert len(merged) == 2
        assert merged[0]["agent"] == "imaging"
        assert merged[1]["agent"] == "neurosurgery"

    def test_sa_outputs_reducer_does_not_overwrite(self):
        """Parallel nodes must not overwrite each other's outputs."""
        stage1 = [{"agent": "imaging", "output": {}}]
        stage2 = [{"agent": "molecular", "output": {}}]
        combined = operator.add(stage1, stage2)
        agents = [e["agent"] for e in combined]
        assert "imaging" in agents
        assert "molecular" in agents

    def test_sa_outputs_reducer_with_empty_initial(self):
        """operator.add with empty initial list works."""
        initial: List[Dict] = []
        new = [{"agent": "oncology", "output": {}}]
        merged = operator.add(initial, new)
        assert len(merged) == 1
        assert merged[0]["agent"] == "oncology"

    def test_debate_logs_reducer_appends_strings(self):
        """operator.add reducer: debate_logs from sequential calls append."""
        existing = ["Round 1: imaging vs neurosurgery"]
        new = ["Round 2: resolution"]
        merged = operator.add(existing, new)
        assert len(merged) == 2
        assert "Round 1" in merged[0]
        assert "Round 2" in merged[1]

    def test_messages_add_messages_behavior(self):
        """add_messages reducer: new messages append to existing."""
        from langchain_core.messages import HumanMessage, AIMessage
        from langgraph.graph.message import add_messages
        existing = [HumanMessage(content="patient data")]
        new_msgs = [AIMessage(content="triage result")]
        merged = add_messages(existing, new_msgs)
        assert len(merged) == 2

    def test_add_messages_deduplicates_by_id(self):
        """add_messages deduplicates messages with the same id."""
        from langchain_core.messages import AIMessage
        from langgraph.graph.message import add_messages
        msg = AIMessage(content="first version", id="msg-001")
        updated = AIMessage(content="updated version", id="msg-001")
        merged = add_messages([msg], [updated])
        # Same id -> deduplication: only one message with updated content
        assert len(merged) == 1
        assert merged[0].content == "updated version"

    def test_add_messages_with_empty_existing(self):
        """add_messages with empty existing list."""
        from langchain_core.messages import HumanMessage
        from langgraph.graph.message import add_messages
        merged = add_messages([], [HumanMessage(content="hello")])
        assert len(merged) == 1


class TestMDTStateAnnotations:
    def test_mdtstate_can_be_imported(self):
        """MDTState TypedDict is importable."""
        from core.v9_state import MDTState
        assert MDTState is not None

    def test_mdtstate_has_messages_key(self):
        from core.v9_state import MDTState
        assert "messages" in MDTState.__annotations__

    def test_mdtstate_has_sa_outputs_key(self):
        from core.v9_state import MDTState
        assert "sa_outputs" in MDTState.__annotations__

    def test_mdtstate_has_conflicts_detected_key(self):
        from core.v9_state import MDTState
        assert "conflicts_detected" in MDTState.__annotations__

    def test_mdtstate_has_final_report_key(self):
        from core.v9_state import MDTState
        assert "final_report" in MDTState.__annotations__

    def test_mdtstate_has_egr_score_key(self):
        from core.v9_state import MDTState
        assert "egr_score" in MDTState.__annotations__

    def test_mdtstate_has_gate_1_passed_key(self):
        from core.v9_state import MDTState
        assert "gate_1_passed" in MDTState.__annotations__

    def test_mdtstate_has_gate_2_passed_key(self):
        from core.v9_state import MDTState
        assert "gate_2_passed" in MDTState.__annotations__

    def test_mdtstate_has_gate_3_passed_key(self):
        from core.v9_state import MDTState
        assert "gate_3_passed" in MDTState.__annotations__

    def test_mdtstate_has_triage_flags_key(self):
        from core.v9_state import MDTState
        assert "triage_flags" in MDTState.__annotations__

    def test_mdtstate_has_patient_input_key(self):
        from core.v9_state import MDTState
        assert "patient_input" in MDTState.__annotations__

    def test_mdtstate_has_patient_identity_keys(self):
        from core.v9_state import MDTState
        assert "patient_id" in MDTState.__annotations__
        assert "patient_source_file" in MDTState.__annotations__
        assert "patient_visit_label" in MDTState.__annotations__

    def test_mdtstate_has_debate_logs_key(self):
        from core.v9_state import MDTState
        assert "debate_logs" in MDTState.__annotations__

    def test_mdtstate_has_audit_passed_key(self):
        from core.v9_state import MDTState
        assert "audit_passed" in MDTState.__annotations__

    def test_agent_call_state_importable(self):
        """AgentCallState is also defined in v9_state."""
        from core.v9_state import AgentCallState
        assert "agent_name" in AgentCallState.__annotations__
        assert "patient_input" in AgentCallState.__annotations__


class TestDeterministicSkillResultsReducer:
    def test_merge_dict_state_combines_deterministic_skill_results(self):
        from core.v9_state import merge_dict_state

        merged = merge_dict_state(
            {"oncokb": {"EGFR": "ok"}},
            {"prognostic_context": {"can_calculate": True}},
        )

        assert merged == {
            "oncokb": {"EGFR": "ok"},
            "prognostic_context": {"can_calculate": True},
        }

    def test_merge_dict_state_later_write_overrides_same_key(self):
        from core.v9_state import merge_dict_state

        merged = merge_dict_state(
            {"prognostic_context": {"can_calculate": False}},
            {"prognostic_context": {"can_calculate": True}},
        )

        assert merged["prognostic_context"]["can_calculate"] is True

    def test_list_add_preserves_order(self):
        """operator.add on lists is order-preserving."""
        a = [1, 2, 3]
        b = [4, 5, 6]
        assert operator.add(a, b) == [1, 2, 3, 4, 5, 6]
