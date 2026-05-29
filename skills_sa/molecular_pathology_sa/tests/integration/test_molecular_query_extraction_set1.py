"""Optional live-LLM query extraction checks for real Set-1 private cases.

These tests intentionally do not call OncoKB. They verify whether an LLM that
has read the molecular evidence SKILL can emit simple tool arguments that the
deterministic Python query planner can normalize.

Run explicitly:
    RUN_LIVE_MOLECULAR_QUERY_LLM=1 PYTHONPATH=. pytest -q \
      skills_sa/molecular_pathology_sa/tests/integration/test_molecular_query_extraction_set1.py -s
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(PROJECT_ROOT))

from skills.molecular_evidence_tools.scripts import api_tools
from utils.llm_factory import get_subagent_client_langchain


SET1_DIR = PROJECT_ROOT / "patient_input" / "Set-1"
SA_SKILL_MD = PROJECT_ROOT / "skills_sa" / "molecular_pathology_sa" / "SKILL.md"
SKILL_MD = PROJECT_ROOT / "skills" / "molecular_evidence_tools" / "SKILL.md"
ALIAS_TABLE = PROJECT_ROOT / "skills" / "molecular_evidence_tools" / "data" / "oncokb_variant_aliases.json"


class ExtractedMolecularQuery(BaseModel):
    gene: str = Field(description="HUGO gene symbol, e.g. EGFR, KRAS, ERBB2, MET")
    alteration: str = Field(description="Minimal patient-record wording to pass to oncokb_query_skill")
    tumor_type: str = Field(description="Primary tumor type for OncoKB tumorType")
    should_query_oncokb: bool = Field(description="False for negative/low-expression biomarkers")
    source_phrase: str = Field(description="Exact or near-exact patient-record phrase supporting this query")


class ExtractedMolecularQueries(BaseModel):
    queries: list[ExtractedMolecularQuery]


def _patient_text(case_id: str) -> str:
    return (SET1_DIR / f"patient_{case_id}_input.txt").read_text(encoding="utf-8")


def _window(text: str, phrase: str, radius: int = 260) -> str:
    idx = text.index(phrase)
    return text[max(0, idx - radius): idx + len(phrase) + radius]


def _run_llm_extract(case_id: str, anchor_phrases: list[str]) -> ExtractedMolecularQueries:
    if os.environ.get("RUN_LIVE_MOLECULAR_QUERY_LLM") != "1":
        pytest.skip("Set RUN_LIVE_MOLECULAR_QUERY_LLM=1 to run live LLM query extraction checks.")

    text = _patient_text(case_id)
    snippets = "\n\n".join(_window(text, phrase) for phrase in anchor_phrases)
    system_prompt = (
        SA_SKILL_MD.read_text(encoding="utf-8")
        + "\n\nMOLECULAR EVIDENCE TOOL SKILL:\n"
        + SKILL_MD.read_text(encoding="utf-8")
        + "\n\nLOCAL ONCOKB ALIAS TABLE:\n"
        + ALIAS_TABLE.read_text(encoding="utf-8")
        + "\n\nTask: Extract only minimal oncokb_query_skill arguments. "
        "Do not construct URLs, endpoints, JSON strings, or alternate spelling lists. "
        "Use should_query_oncokb=false for negative or low-expression biomarkers."
    )
    llm = get_subagent_client_langchain().with_structured_output(ExtractedMolecularQueries)
    return llm.invoke([
        SystemMessage(content=system_prompt),
        HumanMessage(content=f"CASE {case_id} REAL PATIENT SNIPPETS:\n{snippets}"),
    ])


def _positive_queries(result: ExtractedMolecularQueries) -> list[ExtractedMolecularQuery]:
    return [query for query in result.queries if query.should_query_oncokb]


def _params_match_subset(params: dict, expected_subset: dict) -> bool:
    for key, expected_value in expected_subset.items():
        actual_value = params.get(key)
        if isinstance(expected_value, (set, frozenset, list, tuple)):
            if actual_value not in expected_value:
                return False
            continue
        if actual_value != expected_value:
            return False
    return True


def _assert_query_plans_to(
    result: ExtractedMolecularQueries,
    *,
    gene: str,
    expected_endpoint: str,
    expected_params_subset: dict,
) -> None:
    for query in _positive_queries(result):
        if api_tools._normalize_hugo_symbol(query.gene) != api_tools._normalize_hugo_symbol(gene):
            continue
        endpoint, params = api_tools._oncokb_request_plan(query.gene, query.alteration, query.tumor_type)
        if endpoint == expected_endpoint and any(_params_match_subset(item, expected_params_subset) for item in params):
            return
    raise AssertionError(f"No extracted {gene} query planned to {expected_endpoint} {expected_params_subset}. Got: {result}")


def test_live_llm_set1_638114_extracts_egfr_queries_that_normalize():
    result = _run_llm_extract("638114", ["EGFR19外显子突变", "T790M突变"])

    _assert_query_plans_to(
        result,
        gene="EGFR",
        expected_endpoint="/annotate/mutations/byProteinChange",
        expected_params_subset={"hugoSymbol": "EGFR", "alteration": "E746_A750del"},
    )
    _assert_query_plans_to(
        result,
        gene="EGFR",
        expected_endpoint="/annotate/mutations/byProteinChange",
        expected_params_subset={"hugoSymbol": "EGFR", "alteration": "T790M"},
    )


def test_live_llm_set1_868183_extracts_mutation_and_cna_queries_that_normalize():
    result = _run_llm_extract("868183", ["GNAS", "MYC扩增", "CDKN2A（拷贝数0.7）", "STK11"])

    _assert_query_plans_to(
        result,
        gene="GNAS",
        expected_endpoint="/annotate/mutations/byProteinChange",
        expected_params_subset={"hugoSymbol": "GNAS", "alteration": "R201C"},
    )
    _assert_query_plans_to(
        result,
        gene="MYC",
        expected_endpoint="/annotate/copyNumberAlterations",
        expected_params_subset={"hugoSymbol": "MYC", "copyNameAlterationType": "AMPLIFICATION"},
    )
    _assert_query_plans_to(
        result,
        gene="CDKN2A",
        expected_endpoint="/annotate/copyNumberAlterations",
        expected_params_subset={"hugoSymbol": "CDKN2A", "copyNameAlterationType": {"LOSS", "DELETION"}},
    )


def test_live_llm_set1_747724_and_665548_distinguish_her2_3_plus_from_1_plus():
    positive_result = _run_llm_extract("747724", ["HER-2(3+)"])
    low_result = _run_llm_extract("665548", ["Her2(肿瘤部分1+)"])

    _assert_query_plans_to(
        positive_result,
        gene="ERBB2",
        expected_endpoint="/annotate/copyNumberAlterations",
        expected_params_subset={
            "hugoSymbol": "ERBB2",
            "copyNameAlterationType": "AMPLIFICATION",
        },
    )
    assert not any(
        query.gene.upper() in {"ERBB2", "HER2"}
        for query in _positive_queries(low_result)
    ), low_result


def test_live_llm_set1_708387_extracts_met_cna_and_fusion_queries_that_normalize():
    result = _run_llm_extract("708387", ["MET：检出拷贝数变异（扩增）", "M13M15融合"])

    _assert_query_plans_to(
        result,
        gene="MET",
        expected_endpoint="/annotate/copyNumberAlterations",
        expected_params_subset={"hugoSymbol": "MET", "copyNameAlterationType": "AMPLIFICATION"},
    )
    _assert_query_plans_to(
        result,
        gene="MET",
        expected_endpoint="/annotate/structuralVariants",
        expected_params_subset={
            "hugoSymbolA": "MET",
            "hugoSymbolB": "MET",
            "structuralVariantType": "FUSION",
            "isFunctionalFusion": "true",
        },
    )
