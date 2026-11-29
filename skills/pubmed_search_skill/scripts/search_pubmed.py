#!/usr/bin/env python
"""CLI wrapper around the V9 shared PubMed evidence tools.

The registered SA tool lives in `skills.molecular_evidence_tools`. This script
exists for manual smoke tests and skill examples; it must not fork PubMed API
logic.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from skills.molecular_evidence_tools import pubmed_search_skill  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="PubMed Search Skill CLI")
    parser.add_argument("--query", action="append", help="PubMed query. Repeat for batch fanout.")
    parser.add_argument("--max-results", type=int, default=5)
    args = parser.parse_args()

    queries = [query for query in (args.query or []) if query and query.strip()]
    if not queries:
        print(json.dumps({
            "status": "error",
            "reason": "missing_query",
            "message": "Provide --query at least once.",
        }, ensure_ascii=False, indent=2))
        return 2

    result = json.loads(pubmed_search_skill(queries=queries, max_results_per_query=args.max_results))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") in {"success", "partial"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
