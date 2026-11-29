import json
import os

import pytest

from skills.molecular_evidence_tools import (
    clinical_trials_search_skill,
    cns_drug_db_skill,
    drug_label_lookup_skill,
    normalize_drug_name_skill,
    oncokb_query_skill,
    pubmed_fetch_pmids_skill,
    pubmed_search_skill,
)
from skills.molecular_evidence_tools.scripts import api_tools


def test_oncokb_missing_key_returns_typed_error(monkeypatch):
    monkeypatch.delenv("ONCOKB_API_KEY", raising=False)
    result = json.loads(oncokb_query_skill("EGFR", "L858R", "NSCLC"))
    assert result["status"] == "error"
    assert result["api_status"] == "not_called"
    assert result["annotation_status"] == "not_evaluated"
    assert result["reason"] == "missing_api_key"
    assert "query" in result


def test_oncokb_egfr_del19_alias_fallback(monkeypatch):
    monkeypatch.setenv("ONCOKB_API_KEY", "test-key")
    calls = []

    def fake_get(url, *, headers=None, params=None):
        calls.append(params["alteration"])
        if params["alteration"] == "E746_A750del":
            return {
                "ok": True,
                "data": {
                    "oncogenic": "Oncogenic",
                    "mutationEffect": {"knownEffect": "Gain-of-function"},
                    "highestSensitiveLevel": "LEVEL_1",
                    "highestResistanceLevel": None,
                    "treatments": [
                        {
                            "drugs": [{"drugName": "Osimertinib"}],
                            "level": "LEVEL_1",
                            "alterations": ["E746_A750del"],
                            "description": "EGFR exon 19 deletion sensitive therapy.",
                        }
                    ],
                },
                "url": url,
            }
        return {
            "ok": True,
            "data": {
                "oncogenic": "Unknown",
                "mutationEffect": {"knownEffect": "Unknown"},
                "highestSensitiveLevel": None,
                "highestResistanceLevel": None,
                "treatments": [],
            },
            "url": url,
        }

    monkeypatch.setattr(api_tools, "_safe_get", fake_get)
    result = json.loads(oncokb_query_skill("EGFR", "exon 19 deletion", "NSCLC"))

    assert result["status"] == "success"
    assert result["api_status"] == "success"
    assert result["annotation_status"] == "therapeutic_annotation"
    assert result["alias_applied"] is True
    assert result["normalization_applied"] is True
    assert result["matched_alteration"] == "E746_A750del"
    assert result["highest_sensitive_level"] == "LEVEL_1"
    assert result["therapy_options"][0]["drug"] == "Osimertinib"
    assert calls[:2] == ["exon 19 deletion", "E746_A750del"]


def test_oncokb_query_keeps_retrying_after_biological_annotation_only(monkeypatch):
    monkeypatch.setenv("ONCOKB_API_KEY", "test-key")
    calls = []

    def fake_get(url, *, headers=None, params=None):
        calls.append((params["tumorType"], params.get("alteration")))
        if params["tumorType"] == "Lung Adenocarcinoma" and params.get("alteration") == "T790M":
            return {
                "ok": True,
                "data": {
                    "oncogenic": "Oncogenic",
                    "mutationEffect": {"knownEffect": "Gain-of-function"},
                    "highestSensitiveLevel": "LEVEL_1",
                    "highestResistanceLevel": None,
                    "treatments": [{"drugs": [{"drugName": "Osimertinib"}], "level": "LEVEL_1"}],
                },
                "url": url,
            }
        return {
            "ok": True,
            "data": {
                "oncogenic": "Oncogenic",
                "mutationEffect": {"knownEffect": "Gain-of-function"},
                "highestSensitiveLevel": None,
                "highestResistanceLevel": None,
                "treatments": [],
            },
            "url": url,
        }

    monkeypatch.setattr(api_tools, "_safe_get", fake_get)
    result = json.loads(oncokb_query_skill("EGFR", "T790M", "nsclc_oncogene"))

    assert result["status"] == "success"
    assert result["result_class"] == "therapeutic_annotation"
    assert result["query"]["tumorType"] == "Lung Adenocarcinoma"
    assert result["highest_sensitive_level"] == "LEVEL_1"
    assert ("nsclc_oncogene", "T790M") in calls
    assert ("Lung Adenocarcinoma", "T790M") in calls


def test_oncokb_empty_payload_returns_no_hits_with_reason(monkeypatch):
    monkeypatch.setenv("ONCOKB_API_KEY", "test-key")

    def fake_get(url, *, headers=None, params=None):
        return {
            "ok": True,
            "data": {
                "oncogenic": "Unknown",
                "mutationEffect": {"knownEffect": "Unknown"},
                "highestSensitiveLevel": None,
                "highestResistanceLevel": None,
                "treatments": [],
            },
            "url": url,
        }

    monkeypatch.setattr(api_tools, "_safe_get", fake_get)
    result = json.loads(oncokb_query_skill("SMARCA4", "c.356-2A>T", "Non-Small Cell Lung Cancer"))

    assert result["status"] == "no_hits"
    assert result["api_status"] == "success"
    assert result["annotation_status"] == "no_oncokb_annotation"
    assert result["result_class"] == "no_oncokb_annotation"
    assert result["empty_result_reason"]
    assert result["therapy_options"] == []


def test_oncokb_rejects_ihc_only_inputs_before_api_call(monkeypatch):
    monkeypatch.setenv("ONCOKB_API_KEY", "test-key")

    def fail_if_called(url, *, headers=None, params=None):
        raise AssertionError("IHC-only biomarker should not call OncoKB API")

    monkeypatch.setattr(api_tools, "_safe_get", fail_if_called)
    result = json.loads(oncokb_query_skill("ERBB2", "HER-2(3+)", "Breast Cancer"))

    assert result["status"] == "error"
    assert result["api_status"] == "not_called"
    assert result["annotation_status"] == "not_evaluated"
    assert result["reason"] == "invalid_alteration"


def test_oncokb_query_retries_internal_nsclc_context_as_oncokb_tumor_type(monkeypatch):
    monkeypatch.setenv("ONCOKB_API_KEY", "test-key")
    calls = []

    def fake_get(url, *, headers=None, params=None):
        calls.append((params["tumorType"], params["alteration"]))
        if params["tumorType"] == "Lung Adenocarcinoma" and params["alteration"] == "E746_A750del":
            return {
                "ok": True,
                "data": {
                    "oncogenic": "Oncogenic",
                    "mutationEffect": {"knownEffect": "Gain-of-function"},
                    "highestSensitiveLevel": "LEVEL_1",
                    "highestResistanceLevel": None,
                    "treatments": [
                        {
                            "drugs": [{"drugName": "Osimertinib"}],
                            "level": "LEVEL_1",
                            "alterations": ["E746_A750del"],
                        }
                    ],
                },
                "url": url,
            }
        return {
            "ok": True,
            "data": {
                "oncogenic": "Unknown",
                "mutationEffect": {"knownEffect": "Unknown"},
                "highestSensitiveLevel": None,
                "highestResistanceLevel": None,
                "treatments": [],
            },
            "url": url,
        }

    monkeypatch.setattr(api_tools, "_safe_get", fake_get)
    result = json.loads(oncokb_query_skill("EGFR", "exon 19 deletion", "nsclc_oncogene"))

    assert result["status"] == "success"
    assert result["query"]["tumorType"] == "Lung Adenocarcinoma"
    assert result["matched_alteration"] == "E746_A750del"
    assert result["highest_sensitive_level"] == "LEVEL_1"
    assert ("nsclc_oncogene", "exon 19 deletion") in calls
    assert ("Lung Adenocarcinoma", "E746_A750del") in calls


def test_oncokb_request_plan_uses_official_protein_change_format():
    endpoint, params = api_tools._oncokb_request_plan("BRAF", "BRAF: p.(V600E)", "Melanoma")

    assert endpoint == "/annotate/mutations/byProteinChange"
    assert params == [{"hugoSymbol": "BRAF", "alteration": "V600E", "tumorType": "Melanoma"}]


def test_oncokb_request_plan_converts_hgvs_three_letter_protein_change():
    endpoint, params = api_tools._oncokb_request_plan("KRAS", "p.Gly12Cys", "NSCLC")

    assert endpoint == "/annotate/mutations/byProteinChange"
    assert params[0] == {"hugoSymbol": "KRAS", "alteration": "G12C", "tumorType": "NSCLC"}


def test_oncokb_request_plan_converts_three_letter_deletion_range():
    endpoint, params = api_tools._oncokb_request_plan("EGFR", "p.Glu746_Ala750del", "NSCLC")

    assert endpoint == "/annotate/mutations/byProteinChange"
    assert params[0] == {"hugoSymbol": "EGFR", "alteration": "E746_A750del", "tumorType": "NSCLC"}


def test_oncokb_request_plan_uses_curated_alias_table_for_non_egfr_standard_variants():
    endpoint, params = api_tools._oncokb_request_plan("IDH1", "IDH1 R132H突变阳性", "Glioma")

    assert endpoint == "/annotate/mutations/byProteinChange"
    assert {"hugoSymbol": "IDH1", "alteration": "R132H", "tumorType": "Glioma"} in params


def test_oncokb_request_plan_routes_hgvsg_to_hgvsg_endpoint():
    endpoint, params = api_tools._oncokb_request_plan("EGFR", "7:g.55242465G>A", "NSCLC")

    assert endpoint == "/annotate/mutations/byHGVSg"
    assert params[0] == {"hgvsg": "7:g.55242465G>A", "tumorType": "NSCLC"}


def test_oncokb_request_plan_routes_genomic_location_to_genomic_change_endpoint():
    endpoint, params = api_tools._oncokb_request_plan("BRAF", "7,140453136,140453136,A,T", "Melanoma")

    assert endpoint == "/annotate/mutations/byGenomicChange"
    assert params[0] == {"genomicLocation": "7,140453136,140453136,A,T", "tumorType": "Melanoma"}


def test_oncokb_request_plan_cleans_fusion_partner_suffix():
    endpoint, params = api_tools._oncokb_request_plan("ROS1", "CD74-ROS1 fusion", "NSCLC")

    assert endpoint == "/annotate/structuralVariants"
    assert params[0]["hugoSymbolA"] == "CD74"
    assert params[0]["hugoSymbolB"] == "ROS1"
    assert params[0]["structuralVariantType"] == "FUSION"


def test_oncokb_request_plan_routes_cna_gain():
    endpoint, params = api_tools._oncokb_request_plan("ERBB2", "gain", "Breast Cancer")

    assert endpoint == "/annotate/copyNumberAlterations"
    assert params[0] == {"hugoSymbol": "ERBB2", "copyNameAlterationType": "GAIN", "tumorType": "Breast Cancer"}


def test_oncokb_request_plan_keeps_exon_deletion_as_mutation():
    endpoint, params = api_tools._oncokb_request_plan("EGFR", "exon 19 deletion", "NSCLC")

    assert endpoint == "/annotate/mutations/byProteinChange"
    assert params[0] == {"hugoSymbol": "EGFR", "alteration": "exon 19 deletion", "tumorType": "NSCLC"}
    assert params[1]["alteration"] == "E746_A750del"


def test_oncokb_request_plan_accepts_simple_override_candidates():
    endpoint, params = api_tools._oncokb_request_plan(
        "EGFR",
        "exon 19 deletion",
        "Lung Adenocarcinoma",
        endpoint_hint="protein_change",
        alteration_candidates="E746_A750del;L747_A750delinsP",
        tumor_type_candidates="Non-Small Cell Lung Cancer",
    )

    assert endpoint == "/annotate/mutations/byProteinChange"
    assert {"hugoSymbol": "EGFR", "alteration": "E746_A750del", "tumorType": "Lung Adenocarcinoma"} in params
    assert {"hugoSymbol": "EGFR", "alteration": "L747_A750delinsP", "tumorType": "Non-Small Cell Lung Cancer"} in params


def test_oncokb_request_plan_allows_reference_genome_for_genomic_queries():
    endpoint, params = api_tools._oncokb_request_plan(
        "BRAF",
        "7,140453136,140453136,A,T",
        "Melanoma",
        endpoint_hint="genomic_change",
        reference_genome="GRCh38",
    )

    assert endpoint == "/annotate/mutations/byGenomicChange"
    assert params[0] == {
        "genomicLocation": "7,140453136,140453136,A,T",
        "tumorType": "Melanoma",
        "referenceGenome": "GRCh38",
    }


def test_oncokb_request_plan_respects_explicit_cna_deletion():
    endpoint, params = api_tools._oncokb_request_plan("CDKN2A", "deletion", "Glioma", "cna")

    assert endpoint == "/annotate/copyNumberAlterations"
    assert params[0] == {"hugoSymbol": "CDKN2A", "copyNameAlterationType": "DELETION", "tumorType": "Glioma"}


def test_oncokb_query_uses_hgvsg_endpoint(monkeypatch):
    monkeypatch.setenv("ONCOKB_API_KEY", "test-key")
    calls = []

    def fake_get(url, *, headers=None, params=None):
        calls.append((url, params))
        return {
            "ok": True,
            "data": {
                "oncogenic": "Likely Oncogenic",
                "mutationEffect": {"knownEffect": "Gain-of-function"},
                "highestSensitiveLevel": None,
                "highestResistanceLevel": None,
                "treatments": [],
            },
            "url": url,
        }

    monkeypatch.setattr(api_tools, "_safe_get", fake_get)
    result = json.loads(oncokb_query_skill("EGFR", "7:g.55242465G>A", "NSCLC", alteration_type="hgvsg"))

    assert result["status"] == "success"
    assert calls[0][0].endswith("/annotate/mutations/byHGVSg")
    assert calls[0][1] == {"hgvsg": "7:g.55242465G>A", "tumorType": "NSCLC"}
    assert result["result_class"] == "biological_annotation_only"


def test_oncokb_query_retries_nonprotein_tumor_type_candidates(monkeypatch):
    monkeypatch.setenv("ONCOKB_API_KEY", "test-key")
    calls = []

    def fake_get(url, *, headers=None, params=None):
        calls.append(params["tumorType"])
        if params["tumorType"] == "Non-Small Cell Lung Cancer":
            return {
                "ok": True,
                "data": {
                    "oncogenic": "Oncogenic",
                    "mutationEffect": {"knownEffect": "Gain-of-function"},
                    "highestSensitiveLevel": "LEVEL_1",
                    "highestResistanceLevel": None,
                    "treatments": [{"drugs": [{"drugName": "Crizotinib"}], "level": "LEVEL_1"}],
                },
                "url": url,
            }
        return {
            "ok": True,
            "data": {
                "oncogenic": "Unknown",
                "mutationEffect": {"knownEffect": "Unknown"},
                "highestSensitiveLevel": None,
                "highestResistanceLevel": None,
                "treatments": [],
            },
            "url": url,
        }

    monkeypatch.setattr(api_tools, "_safe_get", fake_get)
    result = json.loads(oncokb_query_skill(
        "ROS1",
        "CD74-ROS1 fusion",
        "nsclc_oncogene",
        endpoint_hint="fusion",
        tumor_type_candidates="Non-Small Cell Lung Cancer",
    ))

    assert result["status"] == "success"
    assert result["query"]["tumorType"] == "Non-Small Cell Lung Cancer"
    assert calls[:2] == ["nsclc_oncogene", "Non-Small Cell Lung Cancer"]


def test_oncokb_query_distinguishes_format_normalization_from_alias(monkeypatch):
    monkeypatch.setenv("ONCOKB_API_KEY", "test-key")

    def fake_get(url, *, headers=None, params=None):
        return {
            "ok": True,
            "data": {
                "oncogenic": "Oncogenic",
                "mutationEffect": {"knownEffect": "Gain-of-function"},
                "highestSensitiveLevel": "LEVEL_1",
                "highestResistanceLevel": None,
                "treatments": [],
            },
            "url": url,
        }

    monkeypatch.setattr(api_tools, "_safe_get", fake_get)
    result = json.loads(oncokb_query_skill("BRAF", "BRAF: p.(V600E)", "Melanoma"))

    assert result["matched_alteration"] == "V600E"
    assert result["alias_applied"] is False
    assert result["normalization_applied"] is True


def test_live_oncokb_query_shapes_when_enabled():
    if os.environ.get("RUN_LIVE_ONCOKB") != "1" or not os.environ.get("ONCOKB_API_KEY"):
        pytest.skip("Set RUN_LIVE_ONCOKB=1 and ONCOKB_API_KEY to run live OncoKB query checks.")

    cases = [
        ("BRAF", "p.(V600E)", "Melanoma"),
        ("EGFR", "exon 19 deletion", "NSCLC"),
        ("ROS1", "CD74-ROS1 fusion", "NSCLC"),
        ("ERBB2", "gain", "Breast Cancer"),
    ]

    for gene, alteration, tumor_type in cases:
        result = json.loads(oncokb_query_skill(gene, alteration, tumor_type))
        assert result["status"] == "success"
        assert result["highest_sensitive_level"] or result["therapy_options"]
        assert result["attempted_queries"]


def test_cns_drug_db_returns_curated_entry():
    result = json.loads(cns_drug_db_skill("osimertinib"))
    assert result["status"] in {"success", "no_hits"}
    if result["status"] == "success":
        assert result["source"] == "local_cns_penetration_db"
        assert result["drug_name"]
        assert "last_reviewed" in result
        assert "csf_plasma_ratio_range" in result
        assert "cns_penetration_rating" in result


def test_cns_drug_db_lorlatinib_pmids_are_not_known_bad_unrelated_records():
    result = json.loads(cns_drug_db_skill("lorlatinib"))

    assert result["status"] == "success"
    assert "33207065" not in result["pmid"]
    assert "36958790" not in result["pmid"]
    assert {"33207094", "35605188", "36535300", "30413378"}.issubset(set(result["pmid"]))


@pytest.mark.parametrize("alias,canonical", [
    ("戈沙妥珠单抗", "sacituzumab govitecan"),
    ("Trodelvy", "sacituzumab govitecan"),
    ("艾立布林", "eribulin"),
    ("Halaven", "eribulin"),
    ("左乙拉西坦", "levetiracetam"),
    ("levetiracetam", "levetiracetam"),
    ("左甲状腺素", "levothyroxine"),
    ("左甲状腺素钠", "levothyroxine"),
    ("优甲乐", "levothyroxine"),
    ("levothyroxine sodium", "levothyroxine"),
    ("daraxonrasib", "daraxonrasib"),
    ("RMC-6236", "daraxonrasib"),
    ("irinotecan hydrochloride", "irinotecan"),
    ("盐酸伊立替康", "irinotecan"),
    ("Vegzelma", "bevacizumab"),
])
def test_normalize_drug_name_resolves_case17_generic_and_brand_identities(alias, canonical):
    result = json.loads(normalize_drug_name_skill(alias))

    assert result["status"] == "success"
    assert result["normalization_status"] == "matched_alias"
    assert result["canonical_drug_name"] == canonical


def test_normalize_drug_name_disambiguates_ivonescimab_from_ivosidenib():
    result = json.loads(normalize_drug_name_skill("依沃西单抗"))

    assert result["status"] == "success"
    assert result["canonical_drug_name"] == "ivonescimab"
    assert "AK112" in result["aliases_tried"]
    assert "SMT112" in result["aliases_tried"]
    assert any("ivosidenib" in warning for warning in result["drug_name_confusion_warnings"])
    assert "ivosidenib" not in result["aliases_tried"]


def test_cns_drug_db_normalizes_chinese_drug_without_confused_hit():
    result = json.loads(cns_drug_db_skill("依沃西单抗"))

    assert result["canonical_drug_name"] == "ivonescimab"
    assert result["input_drug_name"] == "依沃西单抗"
    assert "ivosidenib" not in result["aliases_tried"]
    assert result["status"] in {"success", "no_hits"}


def test_drug_label_openfda_fallback(monkeypatch):
    def fake_get(url, *, headers=None, params=None):
        if "dailymed" in url:
            return {"ok": True, "data": {"data": []}, "url": url}
        return {
            "ok": True,
            "data": {
                "results": [
                    {
                        "openfda": {"generic_name": ["osimertinib"], "route": ["ORAL"]},
                        "warnings_and_precautions": ["QT prolongation and interstitial lung disease have been reported."],
                        "adverse_reactions": ["The most common adverse reactions were rash and diarrhea."],
                    }
                ]
            },
            "url": url,
        }

    monkeypatch.setattr(api_tools, "_safe_get", fake_get)
    result = json.loads(drug_label_lookup_skill("osimertinib"))
    assert result["status"] == "partial"
    assert result["retrieval_status"] == "partial_content"
    assert "dosage_administration" in result["missing_sections"]
    assert result["source"] == "openFDA drug label"
    assert "ECG/QTc and electrolytes" in result["monitoring_labs"]
    assert "pulmonary symptoms/ILD assessment" in result["monitoring_labs"]


def test_drug_label_lookup_uses_normalized_aliases_not_lookalike(monkeypatch):
    calls = []

    def fake_get(url, *, headers=None, params=None):
        calls.append((url, params.copy() if params else {}))
        if "dailymed" in url:
            return {"ok": True, "data": {"data": []}, "url": url}
        return {"ok": True, "data": {"results": []}, "url": url}

    monkeypatch.setattr(api_tools, "_safe_get", fake_get)
    result = json.loads(drug_label_lookup_skill("依沃西单抗"))
    serialized_calls = json.dumps(calls, ensure_ascii=False)

    assert result["canonical_drug_name"] == "ivonescimab"
    assert "ivonescimab" in serialized_calls
    assert "AK112" in serialized_calls
    assert "ivosidenib" not in serialized_calls
    assert "TIBSOVO" not in serialized_calls


def test_pubmed_search_uses_ncbi_api_key_for_esearch_and_efetch(monkeypatch):
    monkeypatch.setenv("NCBI_API_KEY", "test-ncbi-key")
    monkeypatch.setenv("NCBI_EMAIL", "unit@example.org")
    calls = []

    def fake_safe_get(url, *, headers=None, params=None):
        calls.append(("esearch", params.copy()))
        return {
            "ok": True,
            "data": {
                "esearchresult": {
                    "count": "1",
                    "idlist": ["12345"],
                    "querytranslation": '"ivonescimab"[All Fields]',
                }
            },
            "url": url,
        }

    class FakeResponse:
        text = """
        <PubmedArticleSet>
          <PubmedArticle>
            <MedlineCitation>
              <PMID>12345</PMID>
              <Article>
                <ArticleTitle>Ivonescimab study</ArticleTitle>
                <Journal><Title>Journal</Title></Journal>
                <Abstract><AbstractText>Abstract text.</AbstractText></Abstract>
              </Article>
            </MedlineCitation>
          </PubmedArticle>
        </PubmedArticleSet>
        """

        def raise_for_status(self):
            return None

    def fake_requests_get(url, *, params=None, timeout=None):
        calls.append(("efetch", params.copy()))
        return FakeResponse()

    monkeypatch.setattr(api_tools, "_safe_get", fake_safe_get)
    monkeypatch.setattr(api_tools.requests, "get", fake_requests_get)

    result = json.loads(pubmed_search_skill(queries=["ivonescimab"], max_results_per_query=3))

    assert result["status"] == "success"
    assert result["api_key_used"] is True
    assert result["per_query_results"][0]["query_translation"] == '"ivonescimab"[All Fields]'
    assert result["per_query_results"][0]["pmid_ranked_list"] == ["12345"]
    assert result["deduped_pmid_list"] == ["12345"]
    assert result["articles"][0]["pmid"] == "12345"
    assert result["articles"][0]["pubmed_rank"] == 1
    assert result["articles"][0]["deterministic_relevance_score"] > 0
    assert result["articles"][0]["match_reasons"]
    assert calls[0][1]["api_key"] == "test-ncbi-key"
    assert calls[1][1]["api_key"] == "test-ncbi-key"
    assert "test-ncbi-key" not in json.dumps(result)


def test_pubmed_search_redacts_api_key_from_error(monkeypatch):
    monkeypatch.setenv("NCBI_API_KEY", "secret-ncbi-key")

    def fake_safe_get(url, *, headers=None, params=None):
        return {
            "ok": False,
            "error": f"https://eutils.ncbi.nlm.nih.gov?api_key={params['api_key']}&term=x",
            "url": url,
        }

    monkeypatch.setattr(api_tools, "_safe_get", fake_safe_get)

    result = json.loads(pubmed_search_skill(queries=["ivonescimab"]))

    assert result["status"] == "error"
    assert result["api_key_used"] is True
    assert "secret-ncbi-key" not in result["per_query_results"][0]["error"]
    assert "api_key=<redacted>" in result["per_query_results"][0]["error"]


def test_pubmed_search_fanout_deduplicates_and_preserves_query_hits(monkeypatch):
    def fake_pubmed_search_single(query, max_results=5):
        if query == "ivonescimab colorectal cancer":
            return json.dumps({
                "status": "success",
                "source": "PubMed",
                "query": query,
                "query_translation": query,
                "total_count": 2,
                "pmid_ranked_list": ["1", "2"],
                "api_key_used": True,
                "articles": [
                    {
                        "pmid": "1",
                        "title": "Ivonescimab colorectal cancer study",
                        "abstract_snippet": "clinical trial",
                        "pubmed_rank": 1,
                        "deterministic_relevance_score": 8.0,
                        "match_reasons": ["title_match:ivonescimab"],
                    },
                    {
                        "pmid": "2",
                        "title": "Other study",
                        "abstract_snippet": "",
                        "pubmed_rank": 2,
                        "deterministic_relevance_score": 2.0,
                        "match_reasons": [],
                    },
                ],
            })
        return json.dumps({
            "status": "success",
            "source": "PubMed",
            "query": query,
            "query_translation": query,
            "total_count": 1,
            "pmid_ranked_list": ["1"],
            "api_key_used": True,
            "articles": [
                {
                    "pmid": "1",
                    "title": "Ivonescimab colorectal cancer study",
                    "abstract_snippet": "clinical trial",
                    "pubmed_rank": 1,
                    "deterministic_relevance_score": 5.0,
                    "match_reasons": ["abstract_match:AK112"],
                },
            ],
        })

    monkeypatch.setattr(api_tools, "_pubmed_search_single", fake_pubmed_search_single)

    result = json.loads(pubmed_search_skill(
        queries=["ivonescimab colorectal cancer", "AK112 colorectal cancer"],
        max_results_per_query=3,
    ))

    assert result["status"] == "success"
    assert result["api_key_used"] is True
    assert result["deduped_pmid_list"] == ["1", "2"]
    assert result["articles"][0]["pmid"] == "1"
    assert result["articles"][0]["query_variant_count"] == 2
    assert len(result["articles"][0]["query_hits"]) == 2


def test_pubmed_fetch_pmids_fetches_exact_records_and_reports_missing(monkeypatch):
    monkeypatch.setenv("NCBI_API_KEY", "test-ncbi-key")
    calls = []

    class FakeResponse:
        text = """
        <PubmedArticleSet>
          <PubmedArticle>
            <MedlineCitation>
              <PMID>30059262</PMID>
              <Article>
                <ArticleTitle>Osimertinib CNS activity study</ArticleTitle>
                <Journal><Title>Journal</Title></Journal>
                <Abstract><AbstractText>Brain metastases abstract text.</AbstractText></Abstract>
              </Article>
            </MedlineCitation>
          </PubmedArticle>
        </PubmedArticleSet>
        """

        def raise_for_status(self):
            return None

    def fake_requests_get(url, *, params=None, timeout=None):
        calls.append((url, params.copy()))
        return FakeResponse()

    monkeypatch.setattr(api_tools.requests, "get", fake_requests_get)

    result = json.loads(pubmed_fetch_pmids_skill(pmids=["30059262", "PMID:30059262", "29151359"]))

    assert result["status"] == "success"
    assert result["source"] == "PubMed"
    assert result["requested_pmids"] == ["30059262", "29151359"]
    assert result["found_pmids"] == ["30059262"]
    assert result["missing_pmids"] == ["29151359"]
    assert result["articles"][0]["title"] == "Osimertinib CNS activity study"
    assert calls[0][1]["id"] == "30059262,29151359"
    assert calls[0][1]["api_key"] == "test-ncbi-key"
    assert "test-ncbi-key" not in json.dumps(result)


def _long_structured_pubmed_response(monkeypatch):
    """Synthetic results beyond the search preview, with NCBI inline XML."""
    class FakeResponse:
        text = f"""<PubmedArticleSet><PubmedArticle><MedlineCitation>
          <PMID>123</PMID><Article>
          <ArticleTitle>Trial of <i>Drug A</i> after prior therapy</ArticleTitle>
          <Journal><Title>Synthetic Journal</Title></Journal>
          <Abstract>
            <AbstractText Label="METHODS" NlmCategory="METHODS">{'Eligibility and methods. ' * 90}</AbstractText>
            <AbstractText Label="RESULTS" NlmCategory="RESULTS">Median <i>CNS-PFS</i> was 12.3 months (95% CI, 9.1–15.4); median DOR was <b>not reached</b>.</AbstractText>
            <AbstractText Label="CONCLUSIONS" NlmCategory="CONCLUSIONS">Only stable asymptomatic brain metastases were eligible.</AbstractText>
          </Abstract></Article></MedlineCitation></PubmedArticle></PubmedArticleSet>"""

        def raise_for_status(self):
            return None

    monkeypatch.setattr(api_tools.requests, "get", lambda *a, **kw: FakeResponse())


def test_exact_pubmed_fetch_preserves_late_results_inline_text_and_population(monkeypatch):
    _long_structured_pubmed_response(monkeypatch)
    result = json.loads(pubmed_fetch_pmids_skill(["123"]))
    article = result["articles"][0]
    assert result["status"] == "success"
    assert article["title"] == "Trial of Drug A after prior therapy"
    assert article["abstract_available"] is True
    assert article["abstract_snippet_truncated"] is True
    assert "12.3 months" not in article["abstract_snippet"]
    assert "CNS-PFS was 12.3 months (95% CI, 9.1–15.4)" in article["abstract"]
    assert "median DOR was not reached" in article["abstract"]
    assert article["abstract"].endswith("Only stable asymptomatic brain metastases were eligible.")
    assert article["abstract_sections"][1] == {
        "label": "RESULTS", "category": "RESULTS",
        "text": "Median CNS-PFS was 12.3 months (95% CI, 9.1–15.4); median DOR was not reached.",
    }


def test_pubmed_search_remains_compact_and_signals_need_for_exact_read(monkeypatch):
    _long_structured_pubmed_response(monkeypatch)
    monkeypatch.setattr(api_tools, "_safe_get", lambda *a, **kw: {
        "ok": True, "data": {"esearchresult": {"idlist": ["123"], "count": "1"}},
    })
    result = json.loads(pubmed_search_skill(["Drug A CNS-PFS"], max_results_per_query=1))
    article = result["articles"][0]
    assert article["abstract_available"] is True
    assert article["abstract_snippet_truncated"] is True
    assert len(article["abstract_snippet"]) == 1200
    assert "12.3 months" not in article["abstract_snippet"]
    assert "abstract" not in article and "abstract_sections" not in article


@pytest.mark.parametrize("abstract_xml", ["", "<Abstract><AbstractText /></Abstract>"])
def test_pubmed_missing_abstract_is_explicit_without_invented_text(abstract_xml):
    xml = f"""<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>124</PMID>
      <Article><ArticleTitle>No abstract supplied</ArticleTitle>{abstract_xml}</Article>
      </MedlineCitation></PubmedArticle></PubmedArticleSet>"""
    article = api_tools._parse_pubmed_xml(xml, full_abstract=True)[0]
    assert article["abstract_available"] is False
    assert article["abstract_snippet_truncated"] is False
    assert article["abstract"] == article["abstract_snippet"] == ""
    assert not any(section["text"] for section in article["abstract_sections"])


def test_clinical_trials_compacts_v2_response(monkeypatch):
    def fake_get(url, *, headers=None, params=None):
        return {
            "ok": True,
            "data": {
                "studies": [
                    {
                        "protocolSection": {
                            "identificationModule": {"nctId": "NCT123", "briefTitle": "BRAF trial"},
                            "statusModule": {"overallStatus": "RECRUITING"},
                            "designModule": {"phases": ["PHASE2"]},
                            "conditionsModule": {"conditions": ["Melanoma"]},
                            "armsInterventionsModule": {
                                "interventions": [{"name": "Drug A"}, {"name": "Drug B"}]
                            },
                            "contactsLocationsModule": {
                                "locations": [{"country": "China"}, {"country": "United States"}]
                            },
                        }
                    }
                ]
            },
            "url": url,
        }

    monkeypatch.setattr(api_tools, "_safe_get", fake_get)
    result = json.loads(clinical_trials_search_skill("melanoma", biomarker="BRAF V600E", max_results=1))
    assert result["status"] == "success"
    assert result["trials"][0]["nct_id"] == "NCT123"
    assert "Drug A" in result["trials"][0]["interventions"]


def test_is_invalid_alteration_string():
    from skills.molecular_evidence_tools.scripts.api_tools import _is_invalid_alteration_string

    assert _is_invalid_alteration_string("unknown") is True
    assert _is_invalid_alteration_string("not provided") is True
    assert _is_invalid_alteration_string("未提供") is True
    assert _is_invalid_alteration_string("未知") is True
    assert _is_invalid_alteration_string("野生型") is True
    assert _is_invalid_alteration_string("unknown (patient on afatinib; NGS not provided)") is True

    assert _is_invalid_alteration_string("L858R") is False
    assert _is_invalid_alteration_string("V600E") is False
    assert _is_invalid_alteration_string("EGFR exon 19 deletion") is False


def test_oncokb_query_intercepts_invalid_alteration():
    result_str = oncokb_query_skill("EGFR", "unknown (NGS not provided)", "NSCLC")
    result = json.loads(result_str)
    assert result["status"] == "error"
    assert result["reason"] == "invalid_alteration"
    assert "abstaining from OncoKB query" in result["message"]
