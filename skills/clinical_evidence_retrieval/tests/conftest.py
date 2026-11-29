"""Test bootstrap — ensure repo root is on sys.path."""
import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
_REPO_ROOT = _HERE.parents[3]  # tests -> clinical_evidence_retrieval -> skills -> repo
for p in (_REPO_ROOT, _REPO_ROOT / "skills"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
