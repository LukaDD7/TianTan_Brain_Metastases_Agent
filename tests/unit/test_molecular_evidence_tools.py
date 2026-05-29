import json
import os

import pytest

from skills.molecular_evidence_tools import (
    clinical_trials_search_skill,
    cns_drug_db_skill,
    drug_label_lookup_skill,
    oncokb_query_skill,
)
from skills.molecular_evidence_tools.scripts import api_tools


def test_oncokb_missing_key_returns_typed_error(monkeypatch):
    monkeypatch.delenv("ONCOKB_API_KEY", raising=False)
    result = json.loads(oncokb_query_skill("EGFR", "L858R", "NSCLC"))
    assert result["status"] == "error"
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
    assert result["alias_applied"] is True
    assert result["normalization_applied"] is True
    assert result["matched_alteration"] == "E746_A750del"
    assert result["highest_sensitive_level"] == "LEVEL_1"
    assert result["therapy_options"][0]["drug"] == "Osimertinib"
    assert calls[:2] == ["exon 19 deletion", "E746_A750del"]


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
    captured = {}

    def fake_get(url, *, headers=None, params=None):
        captured["url"] = url
        captured["params"] = params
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
    assert captured["url"].endswith("/annotate/mutations/byHGVSg")
    assert captured["params"] == {"hgvsg": "7:g.55242465G>A", "tumorType": "NSCLC"}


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


def test_drug_label_openfda_fallback(monkeypatch):
    def fake_get(url, *, headers=None, params=None):
        if "dailymed" in url:
            return {"ok": True, "data": {"data": []}, "url": url}
        return {
            "ok": True,
            "data": {
                "results": [
                    {
                        "warnings_and_precautions": ["QT prolongation and interstitial lung disease have been reported."],
                        "adverse_reactions": ["The most common adverse reactions were rash and diarrhea."],
                    }
                ]
            },
            "url": url,
        }

    monkeypatch.setattr(api_tools, "_safe_get", fake_get)
    result = json.loads(drug_label_lookup_skill("osimertinib"))
    assert result["status"] == "success"
    assert result["source"] == "openFDA drug label"
    assert "ECG/QTc and electrolytes" in result["monitoring_labs"]
    assert "pulmonary symptoms/ILD assessment" in result["monitoring_labs"]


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
