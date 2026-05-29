"""Compatibility smoke tests for V9 guideline retrieval.

V9 retired ``core.shared_tools.guideline_tools`` (``search_nccn``,
``search_guideline``, etc.) in favor of the scoped
``skills.clinical_evidence_retrieval.search_evidence`` API.  This file keeps
the root unit test entrypoint useful while asserting the replacement contract.
"""
from __future__ import annotations

import json
from pathlib import Path

from skills.clinical_evidence_retrieval import (
    CORPUS,
    make_search_evidence_tool,
    search_evidence,
)


def _load_result(payload: str) -> dict:
    result = json.loads(payload)
    assert isinstance(result, dict)
    return result


class TestClinicalEvidenceRetrievalCorpus:
    def test_corpus_is_declared(self):
        assert CORPUS, "clinical evidence corpus should not be empty"

    def test_declared_corpus_paths_exist(self):
        missing = [entry.path for entry in CORPUS.values() if not entry.path.exists()]
        assert not missing, f"missing corpus files: {missing[:5]}"

    def test_nccn_cns_corpus_present(self):
        assert "nccn_cns" in CORPUS
        assert CORPUS["nccn_cns"].path.name == "NCCN_CNS.md"
        assert "cns_general" in CORPUS["nccn_cns"].tumor_scope


class TestSearchEvidence:
    def test_returns_json_string(self):
        result = _load_result(
            search_evidence(
                query="brain metastases",
                tumor_context="cns_general",
                intent="recommendation",
                max_results=1,
            )
        )
        assert set(result) >= {"hits", "stop", "tier_searched", "corpora_searched"}

    def test_finds_cns_guideline_hit_with_provenance(self):
        result = _load_result(
            search_evidence(
                query="brain metastases",
                tumor_context="cns_general",
                intent="recommendation",
                max_results=1,
            )
        )
        assert result["stop"] is None
        assert result["hits"], "expected at least one guideline hit"

        provenance = result["hits"][0]["provenance"]
        assert Path(provenance["path"]).exists()
        assert isinstance(provenance["line_range"], list)
        assert len(provenance["line_range"]) == 2
        assert provenance["tier_hit"] in {"practice", "review"}

    def test_no_hits_returns_typed_stop(self):
        result = _load_result(
            search_evidence(
                query="ZZZNEVEREXISTSZZZ",
                tumor_context="cns_general",
                intent="recommendation",
                max_results=1,
            )
        )
        assert result["hits"] == []
        assert result["stop"]["reason"] == "no_hits"

    def test_pk_intent_routes_to_pubmed(self):
        result = _load_result(
            search_evidence(
                query="osimertinib CSF plasma ratio",
                tumor_context="nsclc_oncogene",
                intent="pk_data",
                max_results=1,
            )
        )
        assert result["hits"] == []
        assert result["stop"]["reason"] == "route_to_pubmed"
        assert result["stop"]["route_to"] == "pubmed_search_skill"

    def test_gene_variant_intent_routes_to_oncokb(self):
        result = _load_result(
            search_evidence(
                query="EGFR T790M",
                tumor_context="nsclc_oncogene",
                intent="gene_variant",
                max_results=1,
            )
        )
        assert result["hits"] == []
        assert result["stop"]["reason"] == "route_to_oncokb"
        assert result["stop"]["route_to"] == "oncokb_query_skill"


class TestScopedSearchEvidenceTool:
    def test_out_of_scope_query_is_blocked(self):
        radiation_tool = make_search_evidence_tool(
            {"cns_general": True},
            sa_name="radiation-oncology-specialist",
        )
        result = _load_result(
            radiation_tool(
                query="EGFR targeted therapy",
                tumor_context="nsclc_oncogene",
                intent="recommendation",
                max_results=1,
            )
        )
        assert result["hits"] == []
        assert result["stop"]["reason"] == "out_of_scope"

    def test_in_scope_query_can_return_hits(self):
        radiation_tool = make_search_evidence_tool(
            {"cns_general": True},
            sa_name="radiation-oncology-specialist",
        )
        result = _load_result(
            radiation_tool(
                query="brain metastases",
                tumor_context="cns_general",
                intent="recommendation",
                max_results=1,
            )
        )
        assert result["stop"] is None
        assert result["hits"]

    def test_bound_tool_signature_hides_allowed_scopes(self):
        import inspect

        tool = make_search_evidence_tool({"cns_general": True})
        signature = inspect.signature(tool)
        assert "allowed_scopes" not in signature.parameters
        assert set(signature.parameters) == {
            "query",
            "tumor_context",
            "intent",
            "max_results",
        }
