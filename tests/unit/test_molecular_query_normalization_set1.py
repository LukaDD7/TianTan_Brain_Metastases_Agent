import json
from pathlib import Path

from skills.molecular_evidence_tools.scripts import api_tools


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SET1_DIR = PROJECT_ROOT / "patient_input" / "Set-1"


def _patient_text(case_id: str) -> str:
    return (SET1_DIR / f"patient_{case_id}_input.txt").read_text(encoding="utf-8")


def _planned_params(gene: str, alteration: str, tumor_type: str, alteration_type: str = "auto"):
    endpoint, params = api_tools._oncokb_request_plan(gene, alteration, tumor_type, alteration_type)
    return endpoint, params


def test_set1_638114_egfr_exon19_shorthand_maps_to_protein_aliases():
    text = _patient_text("638114")
    assert "EGFR19外显子突变" in text

    endpoint, params = _planned_params("EGFR", "EGFR19外显子突变", "NSCLC")

    assert endpoint == "/annotate/mutations/byProteinChange"
    assert {"hugoSymbol": "EGFR", "alteration": "E746_A750del", "tumorType": "NSCLC"} in params


def test_set1_638114_egfr_t790m_maps_directly():
    text = _patient_text("638114")
    assert "T790M突变" in text

    endpoint, params = _planned_params("EGFR", "T790M突变", "NSCLC")

    assert endpoint == "/annotate/mutations/byProteinChange"
    assert {"hugoSymbol": "EGFR", "alteration": "T790M", "tumorType": "NSCLC"} in params


def test_set1_605525_kras_g12v_maps_directly():
    text = _patient_text("605525")
    assert "KRAS" in text and "G12V" in text

    endpoint, params = _planned_params("KRAS", "KRAS G12V", "Colorectal Cancer")

    assert endpoint == "/annotate/mutations/byProteinChange"
    assert params == [{"hugoSymbol": "KRAS", "alteration": "G12V", "tumorType": "Colorectal Cancer"}]


def test_set1_747724_her2_ihc_3_plus_routes_to_erbb2_amplification():
    text = _patient_text("747724")
    assert "HER-2(3+)" in text

    endpoint, params = _planned_params("HER2", "HER-2(3+)", "Breast Cancer")

    assert endpoint == "/annotate/copyNumberAlterations"
    assert params == [{"hugoSymbol": "ERBB2", "copyNameAlterationType": "AMPLIFICATION", "tumorType": "Breast Cancer"}]


def test_set1_665548_her2_1_plus_does_not_route_as_amplification():
    text = _patient_text("665548")
    assert "Her2(肿瘤部分1+)" in text

    endpoint, params = _planned_params("ERBB2", "Her2(肿瘤部分1+)", "Gastric Cancer")

    assert endpoint == "/annotate/mutations/byProteinChange"
    assert params == [{"hugoSymbol": "ERBB2", "alteration": "Her2(肿瘤部分1+)", "tumorType": "Gastric Cancer"}]


def test_set1_868183_gnas_hgvs_protein_maps_to_r201c():
    text = _patient_text("868183")
    assert "GNAS" in text and "p.R201C" in text

    endpoint, params = _planned_params("GNAS", "p.R201C", "NSCLC")

    assert endpoint == "/annotate/mutations/byProteinChange"
    assert {"hugoSymbol": "GNAS", "alteration": "R201C", "tumorType": "NSCLC"} in params


def test_set1_868183_myc_amplification_routes_to_cna():
    text = _patient_text("868183")
    assert "MYC扩增" in text

    endpoint, params = _planned_params("MYC", "MYC扩增（拷贝数3.2）", "NSCLC")

    assert endpoint == "/annotate/copyNumberAlterations"
    assert {"hugoSymbol": "MYC", "copyNameAlterationType": "AMPLIFICATION", "tumorType": "NSCLC"} in params


def test_set1_868183_cdkn2a_low_copy_number_routes_to_loss():
    text = _patient_text("868183")
    assert "CDKN2A（拷贝数0.7）" in text

    endpoint, params = _planned_params("CDKN2A", "拷贝数0.7", "NSCLC")

    assert endpoint == "/annotate/copyNumberAlterations"
    assert {"hugoSymbol": "CDKN2A", "copyNameAlterationType": "LOSS", "tumorType": "NSCLC"} in params


def test_set1_868183_stk11_frameshift_preserves_oncokb_protein_change():
    text = _patient_text("868183")
    assert "STK11" in text and "p.G279Cfs*6" in text

    endpoint, params = _planned_params("STK11", "p.G279Cfs*6", "NSCLC")

    assert endpoint == "/annotate/mutations/byProteinChange"
    assert {"hugoSymbol": "STK11", "alteration": "G279Cfs*6", "tumorType": "NSCLC"} in params


def test_set1_708387_met_amplification_routes_to_cna():
    text = _patient_text("708387")
    assert "MET：检出拷贝数变异（扩增）" in text

    endpoint, params = _planned_params("MET", "拷贝数变异（扩增）", "NSCLC")

    assert endpoint == "/annotate/copyNumberAlterations"
    assert {"hugoSymbol": "MET", "copyNameAlterationType": "AMPLIFICATION", "tumorType": "NSCLC"} in params


def test_set1_708387_met_fusion_routes_to_structural_variant():
    text = _patient_text("708387")
    assert "M13M15融合" in text

    endpoint, params = _planned_params("MET", "NM_001127500.3_NM_001127500.3 M13M15融合", "NSCLC")

    assert endpoint == "/annotate/structuralVariants"
    assert params[0]["hugoSymbolA"] == "MET"
    assert params[0]["hugoSymbolB"] == "MET"
    assert params[0]["structuralVariantType"] == "FUSION"


def test_set1_llm_style_query_args_stay_json_serialisable():
    query_args = {
        "gene": "EGFR",
        "alteration": "EGFR19外显子突变",
        "tumor_type": "NSCLC",
    }

    dumped = json.dumps(query_args, ensure_ascii=False, sort_keys=True)
    reloaded = json.loads(dumped)

    assert reloaded == query_args
