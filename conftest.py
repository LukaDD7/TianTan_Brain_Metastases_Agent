"""Keep the default regression suite offline and deterministic.

These modules perform live provider calls rather than testing a local contract.
They remain available for deliberate connectivity checks, but require one
explicit opt-in so an ordinary test run cannot hang or spend model calls.
"""
import os
import pytest


LIVE_LLM_TEST_FILES = {
    'test_v9_graph_e2e.py',
    'test_v9_triage_e2e.py',
    'test_node_debate_integration.py',
    'test_node_evidence_audit_integration.py',
    'test_node_orchestrator_review_integration.py',
    'test_evidence_auditor_sa_e2e.py',
    'test_imaging_sa_e2e.py',
    'test_molecular_pathology_sa_e2e.py',
    'test_neurosurgery_sa_e2e.py',
    'test_primary_oncology_sa_e2e.py',
    'test_radiation_sa_e2e.py',
}


def pytest_collection_modifyitems(items):
    if os.environ.get('MDT_RUN_LIVE_LLM_TESTS') == '1':
        return
    skip = pytest.mark.skip(
        reason='Live LLM connectivity test; set MDT_RUN_LIVE_LLM_TESTS=1 explicitly')
    for item in items:
        if item.path.name in LIVE_LLM_TEST_FILES:
            item.add_marker(skip)
