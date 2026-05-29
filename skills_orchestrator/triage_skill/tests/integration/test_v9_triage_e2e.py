import os
import sys
import json
import unittest
from langchain_core.messages import SystemMessage, HumanMessage

# Ensure project root is in path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../../"))
sys.path.append(project_root)

from schemas.v9_triage_schema import TriageIndicators
from utils.llm_factory import get_subagent_client_langchain
from skills_orchestrator.triage_skill.scripts.triage_resolver import resolve_triage_agents

class TestV9TriageE2E(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        """Set up the LLM and the Skill Prompt once for all tests."""
        try:
            # Using subagent client because it's configured for gpt-5.4-nano per instructions
            cls.llm = get_subagent_client_langchain()
            cls.structured_llm = cls.llm.with_structured_output(TriageIndicators)
        except Exception as e:
            raise unittest.SkipTest(f"Skipping E2E test due to LLM init failure: {e}")

        skill_path = os.path.join(project_root, "skills_orchestrator/triage_skill/SKILL.md")
        with open(skill_path, "r", encoding="utf-8") as f:
            cls.skill_prompt = f.read()

    def test_e2e_lung_cancer_with_mass_effect(self):
        patient_record = """
        Patient is a 65yo male presenting with severe headaches and nausea.
        MRI of the brain shows a 4.5cm lesion in the right frontal lobe with significant midline shift and mass effect.
        Biopsy of lung mass confirms Non-Small Cell Lung Cancer (NSCLC), Adenocarcinoma.
        Tissue has been sent out for EGFR/ALK mutation profiling, results pending.
        """

        # 1. LATENT PHASE: Ask the LLM to strictly extract flags based on the Skill contract
        messages = [
            SystemMessage(content=self.skill_prompt),
            HumanMessage(content=f"Extract the clinical flags from the following record:\n{patient_record}")
        ]

        extracted_flags = self.structured_llm.invoke(messages)

        # Assert the LLM's Latent comprehension is perfect
        self.assertTrue(extracted_flags.has_cns_metastases, "Failed to detect CNS mets")
        self.assertTrue(extracted_flags.primary_tumor_known, "Failed to detect known primary (NSCLC)")
        self.assertTrue(extracted_flags.has_mass_effect_or_hydrocephalus, "Failed to detect mass effect / midline shift")
        self.assertTrue(extracted_flags.needs_molecular_testing, "Failed to detect pending mutation profiling")

        # 2. DETERMINISTIC PHASE: Pass the structured flags to the Python resolver
        agents_to_call = resolve_triage_agents(extracted_flags.model_dump())

        # Assert the Determistic Router obeyed the rules based on the LLM's findings
        self.assertIn("imaging-specialist", agents_to_call)
        self.assertIn("neurosurgery-specialist", agents_to_call)
        self.assertIn("primary-oncology-specialist", agents_to_call)
        self.assertIn("molecular-pathology-specialist", agents_to_call)
        self.assertIn("radiation-oncology-specialist", agents_to_call)

    def test_e2e_unknown_primary_no_mass_effect(self):
        patient_record = """
        45yo female with incidental finding of two small 1cm nodules in the parietal lobe on screening MRI.
        No mass effect. No midline shift.
        Patient has no history of cancer. Extensive workup (CT chest/abdomen/pelvis, PET) has failed to identify a primary source.
        """

        messages = [
            SystemMessage(content=self.skill_prompt),
            HumanMessage(content=f"Extract the clinical flags from the following record:\n{patient_record}")
        ]

        extracted_flags = self.structured_llm.invoke(messages)

        # Assert Latent comprehension
        self.assertTrue(extracted_flags.has_cns_metastases)
        self.assertFalse(extracted_flags.primary_tumor_known, "Should be False for CUP (Cancer of Unknown Primary)")
        self.assertFalse(extracted_flags.has_mass_effect_or_hydrocephalus)

        # Deterministic check
        agents_to_call = resolve_triage_agents(extracted_flags.model_dump())

        self.assertIn("imaging-specialist", agents_to_call)
        self.assertIn("radiation-oncology-specialist", agents_to_call)
        self.assertNotIn("neurosurgery-specialist", agents_to_call) # No mass effect, so neurosurgery shouldn't be summoned automatically
        self.assertNotIn("primary-oncology-specialist", agents_to_call) # No primary known

if __name__ == '__main__':
    unittest.main()
