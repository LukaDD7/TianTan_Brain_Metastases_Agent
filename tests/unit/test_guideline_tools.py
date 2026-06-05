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
                query="wbrt standard doses include 30 gy",
                tumor_context="cns_general",
                intent="dose",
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

    def test_pk_intent_does_not_block_guideline_search(self):
        result = _load_result(
            search_evidence(
                query="osimertinib CSF plasma ratio",
                tumor_context="nsclc_oncogene",
                intent="pk_data",
                max_results=1,
            )
        )
        assert "hits" in result
        assert not (result.get("stop") or {}).get("route_to")

    def test_gene_variant_intent_does_not_block_guideline_search(self):
        result = _load_result(
            search_evidence(
                query="patients with egfr exon 20 insertions",
                tumor_context="nsclc_oncogene",
                intent="gene_variant",
                max_results=1,
            )
        )
        assert result["hits"]
        assert result.get("stop") is None

    def test_broad_guideline_query_requests_refinement(self):
        result = _load_result(
            search_evidence(
                query="brain metastases",
                tumor_context="cns_general",
                intent="recommendation",
                max_results=1,
            )
        )
        assert result["hits"] == []
        assert result["stop"]["reason"] == "too_many_hits"
        assert "more specific" in result["stop"]["message"]


class TestScopedSearchEvidenceTool:
    def test_out_of_scope_corpus_is_blocked_when_visibility_is_narrow(self):
        radiation_tool = make_search_evidence_tool(
            {"cns_general": True},
            sa_name="radiation-oncology-specialist",
        )
        result = _load_result(
            radiation_tool(
                query="EGFR targeted therapy",
                corpus_id="esmo_nsclc_oncogene",
                max_results=1,
            )
        )
        assert result["hits"] == []
        assert result["stop"]["reason"] == "out_of_scope"

    def test_in_scope_corpus_can_return_hits(self):
        radiation_tool = make_search_evidence_tool(
            {"cns_general": True},
            sa_name="radiation-oncology-specialist",
        )
        result = _load_result(
            radiation_tool(
                query="wbrt standard doses include 30 gy",
                corpus_id="nccn_cns",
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
            "corpus_id",
            "max_results",
        }
