"""Deterministic drug-drug interaction lookup tool."""

from __future__ import annotations

import json

from .scripts.check_interaction import check_drug_interaction


def drug_interaction_skill(
    drug_a: str = "",
    drug_b: str = "",
    drug1: str = "",
    drug2: str = "",
) -> str:
    """Check one drug pair through NLM RxNav and return auditable JSON."""

    drug_a = (drug_a or drug1).strip()
    drug_b = (drug_b or drug2).strip()
    if not drug_a or not drug_b:
        return json.dumps(
            {
                "status": "error",
                "reason": "missing_drug_pair",
                "source": "NLM RxNav Interaction API",
                "drug_a": drug_a,
                "drug_b": drug_b,
                "interaction_found": None,
                "interaction_status": "unknown",
            },
            ensure_ascii=False,
        )

    source_text = check_drug_interaction(drug_a, drug_b)
    status = "success"
    interaction_found = False
    if source_text.startswith("❌"):
        status = "error"
    elif source_text.startswith("⚠️"):
        interaction_found = True

    if status == "error":
        interaction_found = None
    return json.dumps(
        {
            "interaction_status": "unknown" if status == "error" else "found" if interaction_found else "not_reported_by_source",
            "retryable": status == "error",
            "status": status,
            "source": "NLM RxNav Interaction API",
            "drug_a": drug_a,
            "drug_b": drug_b,
            "interaction_found": interaction_found,
            "source_text": source_text,
        },
        ensure_ascii=False,
    )


__all__ = ["drug_interaction_skill"]
