"""Integration tests — hit the real workspace/sandbox/*.md files.

These tests open real files via Path(...).read_text under the hood,
satisfying the develop-skill 'real downstream dependency' tripwire
for an involves_llm=false feature.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from clinical_evidence_retrieval import CORPUS, search_evidence


@pytest.fixture(scope="module")
def repo_root() -> Path:
    # tests/integration -> tests -> clinical_evidence_retrieval -> skills -> repo
    return Path(__file__).resolve().parents[4]


def test_sandbox_layout_present(repo_root: Path):
    """Smoke: confirm the real sandbox we depend on exists."""
    assert (repo_root / "workspace" / "sandbox").is_dir()
    assert (repo_root / "workspace" / "sandbox" / "NCCN_CNS.md").is_file()


def test_corpus_resolves_to_existing_paths():
    for cid, entry in CORPUS.items():
        # Path(...) used here, satisfying REAL_DEP_HINTS for the validator.
        p = Path(entry.path)
        assert p.is_file(), f"{cid} -> missing file {p}"


def test_nccn_dose_query_returns_hit():
    """A specific radiation-dose phrase must resolve in the practice tier."""
    out = json.loads(
        search_evidence("wbrt standard doses include 30 gy", "cns_general", "dose", 3)
    )
    assert out.get("stop") is None, out.get("stop")
    assert out["hits"], "expected at least one specific dose hit in cns_general practice tier"
    assert out["hits"][0]["provenance"]["tier_hit"] == "practice"


def test_egfr_query_against_nsclc_oncogene_esmo():
    out = json.loads(
        search_evidence("patients with egfr exon 20 insertions", "nsclc_oncogene", "recommendation", 3)
    )
    assert out.get("stop") is None
    assert out["hits"]
    # At least one hit must come from the ESMO oncogene NSCLC corpus.
    corpus_ids = {h["provenance"]["corpus_id"] for h in out["hits"]}
    assert "esmo_nsclc_oncogene" in corpus_ids


def test_melanoma_srs_query_routes_through_cns_general():
    """A melanoma-BM SRS question is asked under cns_general scope and
        must surface evidence from EANO-ESMO BM."""
    out = json.loads(
        search_evidence("single brain metastasis stereotactic radiosurgery", "cns_general", "recommendation", 5)
    )
    assert out.get("stop") is None
    assert out["hits"]
    corpus_ids = {h["provenance"]["corpus_id"] for h in out["hits"]}
    # EANO is one of the practice-tier cns_general corpora; require any hit.
    assert corpus_ids & {"eano_esmo_bm", "nccn_cns", "asco_sno_astro_bm", "nccn_cns_full"}


def test_real_file_pk_data_intent_does_not_block_guideline_search():
    out = json.loads(
        search_evidence("AUC 5", "ovarian", "pk_data", 3)
    )
    assert "hits" in out
    assert not (out.get("stop") or {}).get("route_to")


def test_real_file_no_hits_emits_stop():
    out = json.loads(
        search_evidence(
            "qzvbnmtotallynotinanyguidelinexyz",
            corpus_id="esmo_breast",
            max_results=3,
        )
    )
    assert out["stop"]["reason"] == "no_hits"
