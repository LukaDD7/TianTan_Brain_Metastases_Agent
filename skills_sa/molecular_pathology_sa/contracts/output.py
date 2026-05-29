"""
contracts/output.py — Molecular Pathology SA Output Contract

Re-exports MolecularOutput from the canonical schema location so that
the skill's own contract module is self-contained and importable without
knowing the project-wide schema path.
"""

# The authoritative Pydantic model is defined in:
#   schemas/v6_expert_schemas.py — class MolecularOutput
#
# This module re-exports it to make the contract explicit and provide
# a single import target for tests and orchestrator nodes.

import sys
import os

# Allow importing from project root when running tests or standalone scripts
_project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../../"))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from schemas.v6_expert_schemas import MolecularOutput  # noqa: F401

__all__ = ["MolecularOutput"]
