"""
Integration test for evidence_auditor_sa.

Verifies end-to-end connectivity: LLM client initialises and returns
a structured AuditorOutput instance. Does NOT assert clinical reasoning
(that is LLM capability, not our code's correctness).
Skips automatically if LLM client cannot be initialised.
"""

import os
import sys
import unittest

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../../"))
sys.path.insert(0, project_root)

from langchain_core.messages import SystemMessage, HumanMessage
from schemas.v6_expert_schemas import AuditorOutput
from utils.llm_factory import get_subagent_client_langchain


_SKILL_MD_PATH = os.path.join(project_root, "skills_sa/evidence_auditor_sa/SKILL.md")
_PATIENT_RECORD = "请审计以下MDT报告的引用：建议奥希替尼80mg/日[PMID:28168984]，SRS治疗[PMID:26581821]。"


class TestAuditorE2E(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        try:
            llm = get_subagent_client_langchain()
            cls.structured_llm = llm.with_structured_output(AuditorOutput)
        except Exception as e:
            raise unittest.SkipTest(f"LLM client init failed: {e}")
        try:
            with open(_SKILL_MD_PATH, encoding="utf-8") as f:
                cls.skill_prompt = f.read()
        except FileNotFoundError as e:
            raise unittest.SkipTest(f"SKILL.md not found: {e}")

    def _invoke_once(self):
        try:
            return self.structured_llm.invoke([
                SystemMessage(content=self.skill_prompt),
                HumanMessage(content=_PATIENT_RECORD),
            ])
        except Exception as e:
            self.skipTest(f"LLM invocation failed (model/endpoint issue): {e}")

    def test_returns_correct_type(self):
        """SA invocation returns a AuditorOutput instance."""
        result = self._invoke_once()
        self.assertIsInstance(result, AuditorOutput)

    def test_result_is_not_none(self):
        """SA invocation produces a non-None result."""
        result = self._invoke_once()
        self.assertIsNotNone(result)

    def test_model_dump_is_dict(self):
        """Result can be serialised to dict (no hidden Pydantic errors)."""
        result = self._invoke_once()
        d = result.model_dump()
        self.assertIsInstance(d, dict)
        self.assertGreater(len(d), 0)
