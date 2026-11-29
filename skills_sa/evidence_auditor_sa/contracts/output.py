"""
contracts/output.py — Evidence Auditor SA Output Contract

Re-exports AuditorOutput and AuditFinding from the canonical schema location
so that the skill's own contract module is self-contained and importable
without knowing the project-wide schema path.
"""

# The authoritative Pydantic models are defined in:
#   schemas/v6_expert_schemas.py — class AuditorOutput, class AuditFinding
#
# This module re-exports them to make the contract explicit and provide
# a single import target for tests and orchestrator nodes.

import sys
import os

# Allow importing from project root when running tests or standalone scripts
_project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../../"))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from schemas.v6_expert_schemas import AuditorOutput, AuditFinding  # noqa: F401

__all__ = ["AuditorOutput", "AuditFinding"]
