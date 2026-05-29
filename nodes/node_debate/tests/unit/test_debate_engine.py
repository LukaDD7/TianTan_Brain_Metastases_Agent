"""Unit tests for nodes/node_debate/scripts/debate_engine.py.

No LLM calls — uses a mock LLM that returns predictable DebateTurn responses.
"""
import sys
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from nodes.node_debate.scripts.debate_engine import (
    DebateTurn,
    MAX_DEBATE_ROUNDS,
    _load_sa_skill_prompt,
    _run_debate_turn,
    run_debate,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _make_conflict(kdp_id="surgery_indication", majority="No_Surgery",
                   agents=None, minority_options=None):
    agents = agents or ["neurosurgery-specialist"]
    minority_options = minority_options or {"neurosurgery-specialist": "Emergency_Surgery"}
    return {
        "kdp_id": kdp_id,
        "majority_option": majority,
        "conflicting_agents": agents,
        "minority_options": minority_options,
        "message": "Agreement rate 0.5",
    }


def _mock_llm_that_changes_position():
    turn = DebateTurn(
        agent="neurosurgery-specialist",
        kdp_id="surgery_indication",
        round_num=1,
        original_option="Emergency_Surgery",
        revised_option="No_Surgery",
        justification="After reviewing majority evidence, No_Surgery is appropriate.",
        position_changed=True,
    )
    llm = MagicMock()
    llm.with_structured_output.return_value.invoke.return_value = turn
    return llm


def _mock_llm_that_maintains_position():
    turn = DebateTurn(
        agent="neurosurgery-specialist",
        kdp_id="surgery_indication",
        round_num=1,
        original_option="Emergency_Surgery",
        revised_option="Emergency_Surgery",
        justification="Mass effect justifies emergency resection despite majority.",
        position_changed=False,
    )
    llm = MagicMock()
    llm.with_structured_output.return_value.invoke.return_value = turn
    return llm


# ── Tests: MAX_DEBATE_ROUNDS ──────────────────────────────────────────────────

def test_max_debate_rounds_is_2():
    assert MAX_DEBATE_ROUNDS == 2


# ── Tests: _load_sa_skill_prompt ──────────────────────────────────────────────

def test_load_skill_prompt_returns_string():
    prompt = _load_sa_skill_prompt("imaging-specialist")
    assert isinstance(prompt, str)
    assert len(prompt) > 10


def test_load_skill_prompt_unknown_agent_returns_fallback():
    prompt = _load_sa_skill_prompt("unknown-agent-xyz")
    assert "specialist" in prompt.lower() or "unknown-agent-xyz" in prompt


# ── Tests: _run_debate_turn ───────────────────────────────────────────────────

def test_run_debate_turn_changed():
    llm = _mock_llm_that_changes_position()
    turn = _run_debate_turn(
        agent="neurosurgery-specialist",
        kdp_id="surgery_indication",
        original_option="Emergency_Surgery",
        majority_option="No_Surgery",
        minority_options={},
        conflict_message="Agreement rate 0.5",
        skill_prompt="You are a neurosurgeon.",
        round_num=1,
        llm=llm,
    )
    assert turn.position_changed is True
    assert turn.revised_option != turn.original_option


def test_run_debate_turn_maintained():
    llm = _mock_llm_that_maintains_position()
    turn = _run_debate_turn(
        agent="neurosurgery-specialist",
        kdp_id="surgery_indication",
        original_option="Emergency_Surgery",
        majority_option="No_Surgery",
        minority_options={},
        conflict_message="Agreement rate 0.5",
        skill_prompt="You are a neurosurgeon.",
        round_num=1,
        llm=llm,
    )
    assert turn.position_changed is False
    assert turn.revised_option == turn.original_option


def test_run_debate_turn_corrects_position_changed_flag():
    """LLM might return wrong position_changed; engine corrects it."""
    bad_turn = DebateTurn(
        agent="neurosurgery-specialist",
        kdp_id="surgery_indication",
        round_num=1,
        original_option="Emergency_Surgery",
        revised_option="No_Surgery",       # changed
        justification="Revised.",
        position_changed=False,            # WRONG — engine should fix this
    )
    llm = MagicMock()
    llm.with_structured_output.return_value.invoke.return_value = bad_turn
    turn = _run_debate_turn(
        agent="neurosurgery-specialist", kdp_id="surgery_indication",
        original_option="Emergency_Surgery", majority_option="No_Surgery",
        minority_options={}, conflict_message="",
        skill_prompt="", round_num=1, llm=llm,
    )
    assert turn.position_changed is True  # corrected


def test_run_debate_turn_handles_llm_exception():
    llm = MagicMock()
    llm.with_structured_output.return_value.invoke.side_effect = RuntimeError("LLM down")
    turn = _run_debate_turn(
        agent="neurosurgery-specialist", kdp_id="surgery_indication",
        original_option="Emergency_Surgery", majority_option="No_Surgery",
        minority_options={}, conflict_message="",
        skill_prompt="", round_num=1, llm=llm,
    )
    assert turn.position_changed is False
    assert "failed" in turn.justification.lower()


# ── Tests: run_debate ─────────────────────────────────────────────────────────

def test_run_debate_resolves_when_agent_changes():
    records, logs = run_debate([_make_conflict()], llm=_mock_llm_that_changes_position())
    assert records[0].get("resolved") is True
    assert "RESOLVED" in " ".join(logs)


def test_run_debate_escalates_when_no_change():
    records, logs = run_debate([_make_conflict()], llm=_mock_llm_that_maintains_position())
    assert records[0].get("escalated") is True
    assert "ESCALATED" in " ".join(logs)


def test_run_debate_empty_conflicts():
    records, logs = run_debate([], llm=MagicMock())
    assert records == []
    assert logs == []


def test_run_debate_no_conflicting_agents():
    # Build conflict directly — avoid helper's `agents or default` coercion
    conflict = {
        "kdp_id": "surgery_indication",
        "majority_option": "No_Surgery",
        "conflicting_agents": [],
        "minority_options": {},
        "message": "No minority agents",
    }
    records, logs = run_debate([conflict], llm=MagicMock())
    assert records[0].get("escalated") is True


def test_run_debate_at_most_2_rounds_when_not_resolved():
    llm = _mock_llm_that_maintains_position()
    records, logs = run_debate([_make_conflict()], llm=llm)
    # Count actual LLM calls: at most 1 agent × 2 rounds = 2 calls
    call_count = llm.with_structured_output.return_value.invoke.call_count
    assert call_count <= MAX_DEBATE_ROUNDS


def test_run_debate_stops_after_first_round_when_resolved():
    llm = _mock_llm_that_changes_position()
    records, logs = run_debate([_make_conflict()], llm=llm)
    call_count = llm.with_structured_output.return_value.invoke.call_count
    assert call_count == 1  # resolved in round 1 → no round 2


def test_run_debate_preserves_original_record_keys():
    record = _make_conflict()
    record["extra_key"] = "preserved"
    records, _ = run_debate([record], llm=_mock_llm_that_changes_position())
    assert records[0]["extra_key"] == "preserved"


def test_run_debate_multiple_conflicts():
    conflicts = [
        _make_conflict(kdp_id="surgery_indication"),
        _make_conflict(kdp_id="local_therapy_modality", majority="SRS",
                       agents=["radiation-oncology-specialist"],
                       minority_options={"radiation-oncology-specialist": "WBRT"}),
    ]
    # First conflict resolves, second escalates
    call_count = [0]
    def side_effect(messages):
        call_count[0] += 1
        kdp = "surgery_indication" if call_count[0] <= 1 else "local_therapy_modality"
        original = "Emergency_Surgery" if call_count[0] <= 1 else "WBRT"
        revised = "No_Surgery" if call_count[0] <= 1 else "WBRT"
        return DebateTurn(
            agent="any", kdp_id=kdp, round_num=1,
            original_option=original, revised_option=revised,
            justification="test", position_changed=(revised != original),
        )
    llm = MagicMock()
    llm.with_structured_output.return_value.invoke.side_effect = side_effect
    records, logs = run_debate(conflicts, llm=llm)
    assert records[0].get("resolved") is True
    assert records[1].get("escalated") is True
