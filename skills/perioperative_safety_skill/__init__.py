"""Deterministic perioperative medication safety lookup tool."""

from __future__ import annotations

import json

from .scripts.query_periop_db import query_drug


def perioperative_safety_skill(
    drug_name: str = "",
    procedure_type: str = "craniotomy",
    drug: str = "",
) -> str:
    """Lookup perioperative holding guidance for one medication.

    Returns a JSON string so citation replay can deterministically distinguish
    a successful local database hit from a missing entry.
    """

    drug_name = (drug_name or drug).strip()
    if not drug_name:
        return json.dumps(
            {
                "status": "error",
                "reason": "missing_drug_name",
                "source": "local_perioperative_holding_db",
            },
            ensure_ascii=False,
        )

    source_text = query_drug(drug_name)
    if source_text.startswith("未找到"):
        return json.dumps(
            {
                "status": "no_hits",
                "source": "local_perioperative_holding_db",
                "drug_name": drug_name,
                "procedure_type": procedure_type,
                "source_text": source_text,
            },
            ensure_ascii=False,
        )
    return json.dumps(
        {
            "status": "success",
            "source": "local_perioperative_holding_db",
            "drug_name": drug_name,
            "procedure_type": procedure_type,
            "source_text": source_text,
        },
        ensure_ascii=False,
    )


__all__ = ["perioperative_safety_skill"]
