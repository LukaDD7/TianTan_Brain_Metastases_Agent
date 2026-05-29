#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Disease-specific brain metastasis GPA calculator and applicability checker.
Based on: Sperduto et al., 2020 summary report (PMID: 32931399)
         "Survival in Patients With Brain Metastases: Summary Report on the Updated Diagnosis-Specific Graded Prognostic Assessment and Definition of the Eligibility Quotient"
         Journal of Clinical Oncology 2020 

DETERMINISTIC: No LLM inference is used. Input -> disease-specific model ->
required-factor completeness check -> score when safe -> median OS stratum.
"""

import argparse
import json
import sys
from typing import Any, Dict, List, Optional

# =============================================================================
# Structured disease-specific scoring models.
#
# The point maps are intentionally explicit and conservative. If a required
# disease-specific variable is absent, calculate_ds_gpa_structured returns
# can_calculate=False rather than imputing a score.
# =============================================================================

SOURCE_CITATION = "Sperduto et al., JCO 2020 summary report (PMID:32931399)"

PROGNOSTIC_MODELS: Dict[str, Dict[str, Any]] = {
    "NSCLC": {
        "score_system": "Lung-molGPA / updated lung DS-GPA",
        "required": ["kps", "age", "has_ecm", "n_brain_mets", "molecular_positive"],
        "max_score": 4.0,
        "median_os_months_by_stratum": {
            "0.0-1.0": 6.9,
            "1.5-2.0": 13.7,
            "2.5-3.0": 26.5,
            "3.5-4.0": 46.8,
        },
    },
    "BREAST": {
        "score_system": "Breast-GPA / updated breast DS-GPA",
        "required": ["kps", "age", "breast_subtype"],
        "max_score": 4.0,
        "median_os_months_by_stratum": {
            "0.0-1.0": 6.0,
            "1.5-2.0": 12.0,
            "2.5-3.0": 24.6,
            "3.5-4.0": 36.3,
        },
    },
    "MELANOMA": {
        "score_system": "Melanoma-GPA / updated melanoma DS-GPA",
        "required": ["kps", "n_brain_mets"],
        "max_score": 4.0,
        "median_os_months_by_stratum": {
            "0.0-1.0": 5.2,
            "1.5-2.0": 9.6,
            "2.5-3.0": 17.9,
            "3.5-4.0": 34.1,
        },
    },
    "GI": {
        "score_system": "GI-GPA / updated gastrointestinal DS-GPA",
        "required": ["kps", "age", "has_ecm", "n_brain_mets"],
        "max_score": 4.0,
        "median_os_months_by_stratum": {
            "0.0-1.0": 3.1,
            "1.5-2.0": 4.4,
            "2.5-3.0": 6.9,
            "3.5-4.0": 13.5,
        },
    },
    "RCC": {
        "score_system": "RCC-GPA / updated renal cell carcinoma DS-GPA",
        "required": ["kps", "n_brain_mets"],
        "max_score": 4.0,
        "median_os_months_by_stratum": {
            "0.0-1.0": 6.3,
            "1.5-2.0": 12.6,
            "2.5-3.0": 17.8,
            "3.5-4.0": 35.5,
        },
    },
    "LUNG_SCLC": {
        "score_system": "SCLC-GPA / updated small-cell lung cancer DS-GPA",
        "required": ["kps", "age", "has_ecm", "n_brain_mets"],
        "max_score": 4.0,
        "median_os_months_by_stratum": {
            "0.0-1.0": 4.9,
            "1.5-2.0": 7.7,
            "2.5-3.0": 9.6,
            "3.5-4.0": 17.8,
        },
    },
}

TUMOR_TYPE_ALIASES = {
    "nsclc": "NSCLC",
    "non-small cell lung": "NSCLC",
    "lung adenocarcinoma": "NSCLC",
    "lung squamous": "NSCLC",
    "肺腺癌": "NSCLC",
    "肺鳞癌": "NSCLC",
    "非小细胞肺癌": "NSCLC",
    "breast": "BREAST",
    "乳腺癌": "BREAST",
    "melanoma": "MELANOMA",
    "黑色素瘤": "MELANOMA",
    "gi": "GI",
    "colorectal": "GI",
    "gastric": "GI",
    "结直肠癌": "GI",
    "胃癌": "GI",
    "贲门癌": "GI",
    "贲门": "GI",
    "胃食管结合部": "GI",
    "gej": "GI",
    "esophageal": "GI",
    "食管癌": "GI",
    "rcc": "RCC",
    "renal": "RCC",
    "肾细胞癌": "RCC",
    "sclc": "LUNG_SCLC",
    "small cell": "LUNG_SCLC",
    "小细胞肺癌": "LUNG_SCLC",
}


def normalize_tumor_type(tumor_type_raw: str) -> Optional[str]:
    lower_raw = (tumor_type_raw or "").lower()
    for alias, t_type in TUMOR_TYPE_ALIASES.items():
        if alias in lower_raw:
            return t_type
    return None


def _as_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _kps_points(kps: int) -> float:
    if kps <= 60:
        return 0.0
    if kps <= 80:
        return 1.0
    return 2.0


def _compact_stratum(score: float) -> str:
    if score <= 1.0:
        return "0.0-1.0"
    if score <= 2.0:
        return "1.5-2.0"
    if score <= 3.0:
        return "2.5-3.0"
    return "3.5-4.0"


def _category_from_score(score: float) -> str:
    if score <= 1.0:
        return "预后差 (Poor)"
    if score <= 2.0:
        return "预后中等偏下 (Below-Average)"
    if score <= 3.0:
        return "预后中等 (Intermediate)"
    return "预后较好 (Favorable)"


def _breast_subtype_points(subtype: Optional[str]) -> tuple[Optional[str], Optional[float]]:
    if not subtype:
        return None, None
    text = subtype.strip().lower().replace(" ", "")
    if any(key in text for key in ("tnbc", "triple", "三阴")):
        return "TNBC", 0.0
    if "her2" in text and ("hr+" in text or "er+" in text or "pr+" in text or "激素" in text):
        return "HER2+_HR+", 3.0
    if "her2" in text:
        return "HER2+_HR-", 2.0
    if "hr+" in text or "er+" in text or "pr+" in text or "激素" in text:
        return "HR+_HER2-", 1.0
    return subtype, None


def calculate_ds_gpa_structured(
    tumor_type_raw: str,
    kps: Optional[Any] = None,
    age: Optional[int] = None,
    n_brain_mets: Optional[int] = None,
    has_ecm: Optional[bool] = None,
    molecular_positive: Optional[bool] = None,  # NSCLC: EGFR/ALK
    breast_subtype: Optional[str] = None,
    braf_positive: Optional[bool] = None
) -> Dict[str, Any]:
    tumor_key = normalize_tumor_type(tumor_type_raw)

    if tumor_key is None:
        return {
            "applicable": False,
            "can_calculate": False,
            "tumor_type_input": tumor_type_raw,
            "normalized_tumor_type": None,
            "score_system": None,
            "reason": "No supported disease-specific GPA model was matched. Do not force DS-GPA.",
            "supported_tumor_types": sorted(PROGNOSTIC_MODELS),
            "source": SOURCE_CITATION,
        }

    model = PROGNOSTIC_MODELS[tumor_key]
    factors = {
        "kps": _as_int(kps),
        "age": _as_int(age),
        "n_brain_mets": _as_int(n_brain_mets),
        "has_ecm": has_ecm,
        "molecular_positive": molecular_positive,
        "breast_subtype": breast_subtype,
        "braf_positive": braf_positive,
    }
    missing = [
        name for name in model["required"]
        if factors.get(name) is None or factors.get(name) == ""
    ]
    result: Dict[str, Any] = {
        "applicable": True,
        "can_calculate": False,
        "tumor_type_input": tumor_type_raw,
        "normalized_tumor_type": tumor_key,
        "score_system": model["score_system"],
        "required_factors": model["required"],
        "input_factors": factors,
        "missing_factors": missing,
        "factor_points": [],
        "score": None,
        "max_score": model["max_score"],
        "prognostic_category": None,
        "median_os_months": None,
        "median_os_source_stratum": None,
        "source": SOURCE_CITATION,
    }
    if missing:
        result["reason"] = "Required disease-specific GPA factors are missing; report prognostic factors without a numeric score."
        return result

    score = 0.0
    kps_points = _kps_points(factors["kps"])
    score += kps_points
    result["factor_points"].append({"factor": "KPS", "value": factors["kps"], "points": kps_points})

    if tumor_key in {"NSCLC", "SCLC", "LUNG_SCLC", "GI"}:
        age_cutoff = 70 if tumor_key in {"NSCLC", "GI"} else 60
        age_points = 0.5 if factors["age"] < age_cutoff else 0.0
        score += age_points
        result["factor_points"].append({"factor": "age", "value": factors["age"], "cutoff": age_cutoff, "points": age_points})

    if tumor_key in {"NSCLC", "GI", "LUNG_SCLC"}:
        ecm_points = 0.0 if factors["has_ecm"] else 0.5
        score += ecm_points
        result["factor_points"].append({"factor": "extracranial_metastases", "value": factors["has_ecm"], "points": ecm_points})

    if tumor_key in {"NSCLC", "GI", "MELANOMA", "RCC", "LUNG_SCLC"}:
        n = factors["n_brain_mets"]
        if n == 1:
            n_points = 1.0
        elif n == 2:
            n_points = 0.5
        else:
            n_points = 0.0
        if tumor_key in {"MELANOMA", "RCC"}:
            n_points = 1.0 if n == 1 else (0.5 if n <= 4 else 0.0)
        score += n_points
        result["factor_points"].append({"factor": "brain_metastasis_count", "value": n, "points": n_points})

    if tumor_key == "NSCLC":
        mol_points = 1.0 if factors["molecular_positive"] else 0.0
        score += mol_points
        result["factor_points"].append({"factor": "EGFR_or_ALK_positive", "value": factors["molecular_positive"], "points": mol_points})

    if tumor_key == "BREAST":
        subtype_key, subtype_points = _breast_subtype_points(factors["breast_subtype"])
        if subtype_points is None:
            result["missing_factors"] = ["breast_subtype_supported_category"]
            result["reason"] = "Breast subtype is present but not mappable to TNBC, HR+/HER2-, HER2+/HR-, or HER2+/HR+."
            return result
        score += subtype_points
        result["factor_points"].append({"factor": "breast_subtype", "value": subtype_key, "points": subtype_points})

    score = round(min(score, model["max_score"]) * 2) / 2
    stratum = _compact_stratum(score)
    result.update({
        "can_calculate": True,
        "score": score,
        "prognostic_category": _category_from_score(score),
        "median_os_months": model["median_os_months_by_stratum"].get(stratum),
        "median_os_source_stratum": stratum,
        "reason": "Disease-specific GPA calculated from complete required factors.",
    })
    return result


def calculate_ds_gpa(
    tumor_type_raw: str,
    kps: Optional[Any] = None,
    age: Optional[int] = None,
    n_brain_mets: Optional[int] = None,
    has_ecm: Optional[bool] = None,
    molecular_positive: Optional[bool] = None,
    breast_subtype: Optional[str] = None,
    braf_positive: Optional[bool] = None
) -> str:
    result = calculate_ds_gpa_structured(
        tumor_type_raw=tumor_type_raw,
        kps=kps,
        age=age,
        n_brain_mets=n_brain_mets,
        has_ecm=has_ecm,
        molecular_positive=molecular_positive,
        breast_subtype=breast_subtype,
        braf_positive=braf_positive,
    )
    if not result.get("applicable"):
        return (
            f"【疾病特异性预后评分适用性】\n"
            f"原发肿瘤类型：{tumor_type_raw}\n"
            f"结论：未匹配到支持的疾病特异性 GPA 模型；不能强行计算 DS-GPA。\n"
            f"支持模型：{', '.join(result.get('supported_tumor_types', []))}\n"
            f"数据来源：{SOURCE_CITATION}"
        )
    if not result.get("can_calculate"):
        return (
            f"【{result['score_system']} 预后评分适用性】\n"
            f"原发肿瘤类型：{result['normalized_tumor_type']}\n"
            f"结论：关键变量不足，不能可靠计算数值评分或中位 OS。\n"
            f"缺失变量：{', '.join(result.get('missing_factors') or [])}\n"
            f"数据来源：{SOURCE_CITATION}"
        )
    factor_lines = [
        f"  {item['factor']}={item['value']}: +{item['points']}分"
        for item in result["factor_points"]
    ]
    result_lines = [
        f"【{result['score_system']} 预后评分报告】",
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"原发肿瘤类型：{result['normalized_tumor_type']}",
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"评分明细：",
        *factor_lines,
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"GPA 总分：{result['score']:.1f} / {result['max_score']:.1f}",
        f"预后分层：{result['prognostic_category']}",
        f"预计中位总生存（Median OS）：{result['median_os_months']} 个月",
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"[引用格式]: [Local: prognostic_scoring_skill/scripts/calculate_ds_gpa.py] + [PubMed: PMID 32931399]",
        f"数据来源：{SOURCE_CITATION}"
    ]
    return "\n".join(result_lines)


def main():
    parser = argparse.ArgumentParser(
        description="Calculate DS-GPA (Sperduto 2020) for brain metastases prognosis."
    )
    parser.add_argument("--tumor_type", required=True,
                        help="Primary cancer type (e.g., NSCLC, Breast, Melanoma, GI, RCC, SCLC)")
    parser.add_argument("--kps", required=False, default=None,
                        help="Karnofsky Performance Score (e.g., 70, 80, 90)")
    parser.add_argument("--age", type=int, default=None,
                        help="Patient age in years")
    parser.add_argument("--n_brain_mets", type=int, default=None,
                        help="Number of brain metastases")
    parser.add_argument("--ecm", choices=["yes", "no"], default=None,
                        help="Extracranial metastases present? (yes/no)")
    parser.add_argument("--molecular", choices=["positive", "negative"],
                        default=None,
                        help="EGFR/ALK status for NSCLC")
    parser.add_argument("--breast_subtype", default=None,
                        help="Breast cancer subtype: TNBC, HR+HER2-, HER2+HR-, HER2+HR+")
    parser.add_argument("--braf", choices=["positive", "negative"],
                        default=None,
                        help="BRAF mutation status (for Melanoma)")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON instead of a human-readable report.")

    args = parser.parse_args()

    kwargs = dict(
        tumor_type_raw=args.tumor_type,
        kps=args.kps,
        age=args.age,
        n_brain_mets=args.n_brain_mets,
        has_ecm=(args.ecm == "yes") if args.ecm else None,
        molecular_positive=(args.molecular == "positive") if args.molecular else None,
        breast_subtype=args.breast_subtype,
        braf_positive=(args.braf == "positive") if args.braf else None
    )
    if args.json:
        print(json.dumps(calculate_ds_gpa_structured(**kwargs), ensure_ascii=False, indent=2))
    else:
        print(calculate_ds_gpa(**kwargs))


if __name__ == "__main__":
    main()
