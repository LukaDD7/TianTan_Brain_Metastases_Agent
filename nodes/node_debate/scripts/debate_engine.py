"""
nodes/node_debate/scripts/debate_engine.py

Core debate logic extracted for testability.
node_debate in core/v9_orchestrator_graph.py calls these functions.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

MAX_DEBATE_ROUNDS = 2

# Mapping from SA agent-name to skills_sa/<dir> name
_SA_SKILL_DIR_MAP = {
    "imaging-specialist": "imaging_sa",
    "primary-oncology-specialist": "primary_oncology_sa",
    "neurosurgery-specialist": "neurosurgery_sa",
    "radiation-oncology-specialist": "radiation_sa",
    "molecular-pathology-specialist": "molecular_pathology_sa",
    "evidence-auditor": "evidence_auditor_sa",
}

_PROJECT_ROOT = Path(__file__).resolve().parents[4]


class DebateTurn(BaseModel):
    """One SA's response in a single debate round."""
    agent: str = Field(description="The SA responding.")
    kdp_id: str = Field(description="The KDP under dispute.")
    round_num: int = Field(description="Round number (1 or 2).")
    original_option: str = Field(description="The minority option this SA originally held.")
    revised_option: str = Field(
        description="SA's position after reconsidering. Same as original if unchanged."
    )
    justification: str = Field(description="Clinical justification (50 words max).")
    position_changed: bool = Field(description="True if revised_option != original_option.")


def _load_sa_skill_prompt(agent_name: str) -> str:
    """Load the SA's SKILL.md so debate stays in the SA's clinical lane."""
    skill_dir = _SA_SKILL_DIR_MAP.get(agent_name)
    if skill_dir:
        skill_path = _PROJECT_ROOT / "skills_sa" / skill_dir / "SKILL.md"
        if skill_path.exists():
            return skill_path.read_text(encoding="utf-8")
    # Fallback: generic debate prompt
    return (
        f"You are {agent_name}, a specialist in the TiantanBM MDT. "
        "You are participating in a structured debate about a clinical decision point. "
        "Respond within your clinical specialty only."
    )


def _run_debate_turn(
    agent: str,
    kdp_id: str,
    original_option: str,
    majority_option: str,
    minority_options: Dict[str, str],
    conflict_message: str,
    skill_prompt: str,
    round_num: int,
    llm,
    run_id: str = "unknown",
    run_dir: str | None = None,
) -> DebateTurn:
    """One bounded LLM call — single SA debate turn with prior checkpointer context recovery."""
    structured_llm = llm.with_structured_output(DebateTurn)

    # Context Recovery: Fetch prior messages and tool call results from the SA's deepagent SQLite checkpointer
    prior_context = ""
    if run_id != "unknown" and run_dir:
        try:
            from core.trace_recorder import get_sa_checkpointer
            from deepagents import create_deep_agent
            from core.sa_configs import get_sa_config

            sa_checkpointer = get_sa_checkpointer(agent, run_dir)
            if sa_checkpointer:
                sa_config = get_sa_config(agent)
                _DEEPAGENTS_PARAMS = {"system_prompt", "tools", "model", "temperature", "subagents", "checkpointer", "memory"}
                agent_kwargs = {k: v for k, v in sa_config.items() if k in _DEEPAGENTS_PARAMS}
                agent_kwargs["checkpointer"] = sa_checkpointer

                agent_instance = create_deep_agent(**agent_kwargs)
                sa_thread_config = {"configurable": {"thread_id": f"{run_id}/{agent}"}}
                prior_state = agent_instance.get_state(sa_thread_config)
                prior_msgs = (prior_state.values or {}).get("messages") or []
                if prior_msgs:
                    msg_summaries = []
                    for m in prior_msgs:
                        if m.content:
                            msg_summaries.append(f"[{m.__class__.__name__}]: {m.content}")
                        if getattr(m, "tool_calls", None):
                            for tc in m.tool_calls:
                                msg_summaries.append(f"[Tool Call]: {tc.get('name')} with args {tc.get('args')}")
                    prior_context = "\n".join(msg_summaries)
                    print(f"  ↩ [Debate - {agent}] Recovered {len(prior_msgs)} prior messages from thread checkpoint.")
        except Exception as e:
            print(f"  ⚠️ [Debate - {agent}] Failed to recover prior SA context: {e}")

    human_content = (
        f"[Structured Debate — Round {round_num}]\n\n"
        f"KDP under dispute: {kdp_id}\n"
        f"MDT majority position: {majority_option}\n"
        f"Your original position: {original_option}\n"
        f"Conflict summary: {conflict_message}\n\n"
        f"Other minority positions: {minority_options}\n\n"
    )
    if prior_context:
        human_content += (
            f"=== Your prior specialist analysis & retrieved evidence context ===\n"
            f"{prior_context}\n\n"
        )
    human_content += (
        "Please reconsider your position given the majority consensus, your own prior findings (shown above), and the conflict. "
        "If you have new clinical evidence or a revised assessment, update revised_option. "
        "If you maintain your original position, set revised_option to your original value "
        "and justify why the clinical evidence supports your minority position. "
        "Keep justification under 50 words."
    )

    try:
        turn = structured_llm.invoke([
            SystemMessage(content=skill_prompt),
            HumanMessage(content=human_content),
        ])
        # Ensure position_changed is accurate (LLM might get it wrong)
        turn.position_changed = (turn.revised_option != original_option)
        return turn
    except Exception as e:
        # Non-blocking: return a maintained position on LLM failure
        return DebateTurn(
            agent=agent,
            kdp_id=kdp_id,
            round_num=round_num,
            original_option=original_option,
            revised_option=original_option,
            justification=f"[Debate turn failed: {e!s:.80}] Maintaining original position.",
            position_changed=False,
        )


def run_debate(
    conflict_records: List[Dict[str, Any]],
    llm,
    run_id: str = "unknown",
    run_dir: str | None = None,
) -> tuple[List[Dict[str, Any]], List[str]]:
    """
    Run the full Round-Robin debate across all conflict records.

    Returns:
        (updated_conflict_records, debate_log_entries)
        Each record gets `resolved: True` or `escalated: True` appended.
    """
    updated_records = [dict(r) for r in conflict_records]  # shallow copy
    log_entries: List[str] = []

    for record in updated_records:
        kdp_id = record.get("kdp_id") or record.get("rule_id", "unknown-kdp")
        majority_option = record.get("majority_option", "majority-position")
        conflicting_agents: List[str] = record.get("conflicting_agents", [])
        minority_options: Dict[str, str] = record.get("minority_options", {})
        conflict_message = record.get("message", record.get("agreement_rate", ""))

        if not conflicting_agents:
            record["escalated"] = True
            log_entries.append(f"[{kdp_id}] No minority agents identified — escalated.")
            continue

        resolved = False
        skill_prompts = {
            agent: _load_sa_skill_prompt(agent) for agent in conflicting_agents
        }

        for round_num in range(1, MAX_DEBATE_ROUNDS + 1):
            for agent in conflicting_agents:
                original_option = minority_options.get(agent, "unknown")
                turn = _run_debate_turn(
                    agent=agent,
                    kdp_id=kdp_id,
                    original_option=original_option,
                    majority_option=majority_option,
                    minority_options={k: v for k, v in minority_options.items() if k != agent},
                    conflict_message=str(conflict_message),
                    skill_prompt=skill_prompts[agent],
                    round_num=round_num,
                    llm=llm,
                    run_id=run_id,
                    run_dir=run_dir,
                )
                log_entry = (
                    f"[{kdp_id}] Round {round_num} | {agent}: "
                    f"{original_option!r} → {turn.revised_option!r} "
                    f"({'CHANGED' if turn.position_changed else 'MAINTAINED'}) | "
                    f"{turn.justification[:80]}"
                )
                log_entries.append(log_entry)

                if turn.position_changed:
                    resolved = True
                    record["resolved"] = True
                    record["resolved_by"] = agent
                    record["resolved_round"] = round_num
                    record["final_consensus"] = turn.revised_option
                    log_entries.append(
                        f"[{kdp_id}] ✅ RESOLVED in round {round_num} — "
                        f"{agent} revised to {turn.revised_option!r}"
                    )
                    break  # stop round-robin for this KDP
            if resolved:
                break  # stop rounds for this KDP

        if not resolved:
            record["escalated"] = True
            log_entries.append(
                f"[{kdp_id}] ⚠️ ESCALATED — no consensus after {MAX_DEBATE_ROUNDS} rounds. "
                f"Minority: {minority_options} vs majority: {majority_option!r}"
            )

    return updated_records, log_entries
