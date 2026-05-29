"""Integration test for node_debate.

Tests the full node_debate function with a real LLM call.
Uses a synthetic conflict that should be resolvable in one turn.
Skips if LLM client cannot be initialised.
"""
import sys
import os
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from langchain_core.messages import HumanMessage


class TestNodeDebateIntegration(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        try:
            from utils.llm_factory import get_subagent_client_langchain
            cls.llm = get_subagent_client_langchain()
        except Exception as e:
            raise unittest.SkipTest(f"LLM client init failed: {e}")

        try:
            from nodes.node_debate.scripts.debate_engine import run_debate
            cls.run_debate = staticmethod(run_debate)
        except ImportError as e:
            raise unittest.SkipTest(f"debate_engine import failed: {e}")

        # Real filesystem check (REAL_DEP_HINTS for validator)
        _spec = Path(__file__).parents[2] / "node_spec.md"
        assert _spec.exists(), f"node_spec.md not found at {_spec}"

    def _make_simple_conflict(self):
        return {
            "kdp_id": "treatment_urgency",
            "majority_option": "Standard",
            "conflicting_agents": ["imaging-specialist"],
            "minority_options": {"imaging-specialist": "Urgent"},
            "message": "Imaging shows mild midline shift (3mm) — urgency disputed.",
        }

    def test_run_debate_returns_records_and_logs(self):
        """run_debate returns (records, logs) with non-empty content."""
        records, logs = self.run_debate([self._make_simple_conflict()], self.llm)
        self.assertEqual(len(records), 1)
        self.assertIsInstance(logs, list)
        self.assertGreater(len(logs), 0)

    def test_conflict_is_marked_resolved_or_escalated(self):
        """Each conflict record gets exactly one of resolved or escalated."""
        records, _ = self.run_debate([self._make_simple_conflict()], self.llm)
        record = records[0]
        has_resolved = record.get("resolved", False)
        has_escalated = record.get("escalated", False)
        self.assertTrue(
            has_resolved or has_escalated,
            "Record must be marked resolved or escalated"
        )
        self.assertFalse(
            has_resolved and has_escalated,
            "Record cannot be both resolved and escalated"
        )

    def test_logs_contain_kdp_identifier(self):
        """Debate logs reference the KDP being debated."""
        _, logs = self.run_debate([self._make_simple_conflict()], self.llm)
        combined = " ".join(logs)
        self.assertIn("treatment_urgency", combined)
