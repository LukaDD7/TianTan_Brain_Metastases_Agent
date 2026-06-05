"""Unit tests for clinical_evidence_retrieval.search_evidence.

These tests use a temporary synthetic corpus to exercise scope,
tier-ordering, fallback, and STOP-routing behaviour without coupling
to the live sandbox content (that's the job of the integration tests).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from clinical_evidence_retrieval.contracts import (
    ScopeSpec,
    SearchEvidenceInput,
)
from clinical_evidence_retrieval.scripts import corpus_catalog as cat
from clinical_evidence_retrieval.scripts.corpus_catalog import CorpusEntry
from clinical_evidence_retrieval.scripts.search_evidence import (
    fetch_evidence_passage,
    list_evidence_corpora,
    make_fetch_evidence_passage_tool,
    make_list_evidence_corpora_tool,
    make_search_evidence_tool,
    search_evidence,
)


# --- Synthetic corpus fixture --------------------------------------------

@pytest.fixture()
def fake_corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Replace CORPUS with three tiny in-memory files for the test."""
    nccn = tmp_path / "nccn.md"
    nccn.write_text(
        "Line 1 unrelated\nrecommend stereotactic radiosurgery 24 Gy\nfinal\n",
        encoding="utf-8",
    )
    eano = tmp_path / "eano.md"
    eano.write_text(
        "EANO header\nstereotactic radiosurgery is standard\n",
        encoding="utf-8",
    )
    review = tmp_path / "review.md"
    review.write_text(
        "review-only content about whole brain radiotherapy\n",
        encoding="utf-8",
    )
    melanoma = tmp_path / "melanoma.md"
    melanoma.write_text("BRAF V600 melanoma practice\n", encoding="utf-8")

    fake = {
        "nccn_cns": CorpusEntry("nccn_cns", nccn, "practice", ("cns_general",)),
        "eano_esmo_bm": CorpusEntry("eano_esmo_bm", eano, "practice", ("cns_general",)),
        "review_x": CorpusEntry("review_x", review, "review", ("cns_general",)),
        "esmo_melanoma": CorpusEntry(
            "esmo_melanoma", melanoma, "practice", ("melanoma",)
        ),
    }
    monkeypatch.setattr(cat, "CORPUS", fake)
    return {k: v.path for k, v in fake.items()}


# --- Pure input validation ------------------------------------------------

def test_input_rejects_empty_query():
    with pytest.raises(Exception):
        SearchEvidenceInput(
            query="   ",
            tumor_context="cns_general",
            intent="recommendation",
        )


def test_empty_query_returns_stop():
    out = json.loads(
        search_evidence("", "cns_general", "recommendation", 3)
    )
    assert out["stop"]["reason"] == "empty_query"


def test_invalid_tumor_context_returns_stop():
    out = json.loads(
        search_evidence("x", "not_a_real_scope", "recommendation", 3)
    )
    assert out["stop"]["reason"] == "no_hits"


def test_pk_data_intent_does_not_block_guideline_search(fake_corpus):
    out = json.loads(
        search_evidence("AUC", "cns_general", "pk_data", 3)
    )
    assert out["stop"]["reason"] == "no_hits"


def test_trial_efficacy_intent_does_not_block_guideline_search(fake_corpus):
    out = json.loads(
        search_evidence("whole brain", "cns_general", "trial_efficacy", 3)
    )
    assert out.get("stop") is None
    assert out["hits"]


def test_gene_variant_intent_does_not_block_guideline_search(fake_corpus):
    out = json.loads(
        search_evidence("BRAF V600", "melanoma", "gene_variant", 3)
    )
    assert out.get("stop") is None
    assert out["hits"]


# --- Scope enforcement ----------------------------------------------------

def test_out_of_scope_blocked(fake_corpus):
    bound = make_search_evidence_tool({"melanoma": True}, sa_name="sa_test")
    out = json.loads(bound("stereotactic", "nccn_cns", 3))
    assert out["stop"]["reason"] == "out_of_scope"
    assert out["hits"] == []


def test_in_scope_allowed(fake_corpus):
    bound = make_search_evidence_tool(
        {"cns_general": True}, sa_name="sa_test"
    )
    out = json.loads(bound("stereotactic", "nccn_cns", 3))
    assert out.get("stop") is None
    assert len(out["hits"]) >= 1


def test_scope_binding_captured():
    bound = make_search_evidence_tool({"breast": True}, sa_name="sa_breast")
    binding = bound.scope_binding
    assert binding.sa_name == "sa_breast"
    assert binding.scope.permits("breast") is True
    assert binding.scope.permits("ovarian") is False


# --- Tier ordering & fallback --------------------------------------------

def test_practice_searched_before_review(fake_corpus):
    """Query exists in both tiers; only practice tier should be searched."""
    # Put 'whole brain' in review but also seed practice with same word.
    nccn = fake_corpus["nccn_cns"]
    nccn.write_text(
        nccn.read_text() + "\nwhole brain radiotherapy considered\n",
        encoding="utf-8",
    )
    out = json.loads(
        search_evidence("whole brain", "cns_general", "recommendation", 5)
    )
    assert out["tier_searched"] == ["practice"]
    for h in out["hits"]:
        assert h["provenance"]["tier_hit"] == "practice"


def test_review_fallback_only_when_practice_empty(fake_corpus):
    """`whole brain` exists only in review tier -> fallback kicks in."""
    out = json.loads(
        search_evidence("whole brain", "cns_general", "recommendation", 5)
    )
    assert "review" in out["tier_searched"]
    assert "practice" in out["tier_searched"]
    assert all(h["provenance"]["tier_hit"] == "review" for h in out["hits"])


def test_nccn_priority_over_eano(fake_corpus):
    """When both practice corpora hit, NCCN must come first."""
    out = json.loads(
        search_evidence("stereotactic radiosurgery", "cns_general", "recommendation", 5)
    )
    assert out["hits"], "expected at least one hit"
    assert out["hits"][0]["provenance"]["corpus_id"] == "nccn_cns"


def test_no_hits_emits_stop(fake_corpus):
    out = json.loads(
        search_evidence("absolutely-not-present-token", "cns_general", "recommendation", 5)
    )
    assert out["stop"]["reason"] == "no_hits"
    assert out["hits"] == []


def test_max_results_caps_hits(fake_corpus):
    """Seed many copies and verify max_results is honoured."""
    nccn = fake_corpus["nccn_cns"]
    nccn.write_text(
        "\n".join(["needle here"] * 20),
        encoding="utf-8",
    )
    out = json.loads(
        search_evidence("needle", "cns_general", "recommendation", 3)
    )
    assert len(out["hits"]) == 3


def test_too_many_hits_returns_refinement_stop(fake_corpus):
    nccn = fake_corpus["nccn_cns"]
    nccn.write_text(
        "\n".join(["needle here"] * 60),
        encoding="utf-8",
    )
    out = json.loads(
        search_evidence(query="needle", corpus_id="nccn_cns", max_results=5)
    )
    assert out["hits"] == []
    assert out["stop"]["reason"] == "too_many_hits"
    assert "more specific" in out["stop"]["message"]
    assert out["corpora_searched"] == ["nccn_cns"]


def test_provenance_fields_present(fake_corpus):
    out = json.loads(
        search_evidence("stereotactic", "cns_general", "recommendation", 1)
    )
    p = out["hits"][0]["provenance"]
    for field in ("corpus_id", "path", "line_range", "tier_hit"):
        assert field in p
    assert isinstance(p["line_range"], list) and len(p["line_range"]) == 2


def test_case_insensitive_match(fake_corpus):
    out = json.loads(
        search_evidence("STEREOTACTIC", "cns_general", "recommendation", 1)
    )
    assert out["hits"], "expected case-insensitive hit"


def test_long_query_matches_across_passage_window(fake_corpus):
    nccn = fake_corpus["nccn_cns"]
    nccn.write_text(
        "brain metastases header\n"
        "patients may receive local treatment\n"
        "stereotactic radiosurgery is listed\n"
        "dose and fractionation are selected by size\n",
        encoding="utf-8",
    )
    out = json.loads(
        search_evidence(
            "stereotactic radiosurgery fractionation brain metastases",
            "cns_general",
            "dose",
            2,
        )
    )
    assert out.get("stop") is None
    assert out["hits"], "expected passage-window hit for multi-line query"


def test_list_evidence_corpora_returns_scoped_catalog(fake_corpus):
    out = json.loads(list_evidence_corpora("cns_general"))
    assert out.get("stop") is None
    assert {h["provenance"]["corpus_id"] for h in out["hits"]} >= {
        "nccn_cns",
        "eano_esmo_bm",
    }


def test_fetch_evidence_passage_returns_physical_lines(fake_corpus):
    out = json.loads(fetch_evidence_passage("nccn_cns", 2, 2))
    assert out.get("stop") is None
    assert out["hits"][0]["text"] == "recommend stereotactic radiosurgery 24 Gy"
    assert out["hits"][0]["provenance"]["line_range"] == [2, 2]


def test_fetch_evidence_passage_caps_long_ranges_at_100_lines(fake_corpus):
    nccn = fake_corpus["nccn_cns"]
    nccn.write_text(
        "\n".join(f"line {idx}" for idx in range(1, 151)),
        encoding="utf-8",
    )
    out = json.loads(fetch_evidence_passage("nccn_cns", 1, 150))
    assert out.get("stop") is None
    assert out["hits"][0]["provenance"]["line_range"] == [1, 100]
    assert len(out["hits"][0]["text"].splitlines()) == 100


def test_fetch_evidence_passage_scope_blocked(fake_corpus):
    bound = make_fetch_evidence_passage_tool({"melanoma": True})
    out = json.loads(bound("nccn_cns", 1, 2))
    assert out["stop"]["reason"] == "out_of_scope"


def test_determinism_same_args_same_bytes(fake_corpus):
    a = search_evidence("stereotactic", "cns_general", "recommendation", 3)
    b = search_evidence("stereotactic", "cns_general", "recommendation", 3)
    assert a == b


def test_factory_signature_is_llm_facing(fake_corpus):
    """Bound tool must NOT expose allowed_scopes in its signature."""
    import inspect

    bound = make_search_evidence_tool({"cns_general": True})
    sig = inspect.signature(bound)
    assert "allowed_scopes" not in sig.parameters
    assert set(sig.parameters) == {"query", "corpus_id", "max_results"}

    list_bound = make_list_evidence_corpora_tool({"cns_general": True})
    assert set(inspect.signature(list_bound).parameters) == set()

    fetch_bound = make_fetch_evidence_passage_tool({"cns_general": True})
    assert set(inspect.signature(fetch_bound).parameters) == {
        "corpus_id",
        "start_line",
        "end_line",
    }


def test_bound_tool_searches_selected_corpus_without_intent_routing(fake_corpus):
    bound = make_search_evidence_tool({"cns_general": True})
    out = json.loads(bound("stereotactic", "nccn_cns", 1))
    assert out.get("stop") is None
    assert out["hits"]


def test_review_only_hit_does_not_search_more_practice(fake_corpus):
    """Once practice tier returns zero hits we move to review, but
    the corpora_searched record must still log every practice corpus
    we tried."""
    out = json.loads(
        search_evidence("whole brain", "cns_general", "recommendation", 5)
    )
    assert "nccn_cns" in out["corpora_searched"]
    assert "eano_esmo_bm" in out["corpora_searched"]
    assert "review_x" in out["corpora_searched"]
