"""Deterministic API wrappers for molecular oncology evidence.

The functions return compact JSON strings because they are exposed directly to
LLM agents as LangChain tools. Network/API failures are represented as data so
the caller can continue with explicit uncertainty.
"""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path
from typing import Any

import requests

ONCOKB_BASE_URL = "https://www.oncokb.org/api/v1"
DAILYMED_BASE_URL = "https://dailymed.nlm.nih.gov/dailymed/services/v2"
OPENFDA_LABEL_URL = "https://api.fda.gov/drug/label.json"
CLINICALTRIALS_V2_URL = "https://clinicaltrials.gov/api/v2/studies"
NCBI_EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
REQUEST_TIMEOUT = 20
PROJECT_ROOT = Path(__file__).resolve().parents[3]
CNS_DRUG_DB_PATH = PROJECT_ROOT / "skills" / "cns_drug_db_skill" / "data" / "cns_penetration_db.json"
ONCOKB_VARIANT_ALIAS_PATH = PROJECT_ROOT / "skills" / "molecular_evidence_tools" / "data" / "oncokb_variant_aliases.json"
DRUG_NAME_ALIAS_PATH = PROJECT_ROOT / "skills" / "molecular_evidence_tools" / "data" / "drug_name_aliases.json"

GENE_SYMBOL_ALIASES = {
    "HER2": "ERBB2",
    "HER-2": "ERBB2",
    "C-ERBB2": "ERBB2",
    "C-ERBB-2": "ERBB2",
}

ONCOKB_TUMOR_TYPE_ALIASES = {
    # Internal guideline/corpus ids used by this repo. These are not OncoKB
    # tumor-type names and can return syntactically successful but clinically
    # empty annotations if passed through unchanged.
    "nsclc_oncogene": ["Lung Adenocarcinoma", "Non-Small Cell Lung Cancer"],
    "nsclc oncogene": ["Lung Adenocarcinoma", "Non-Small Cell Lung Cancer"],
    "nsclc": ["Non-Small Cell Lung Cancer", "Lung Adenocarcinoma"],
    "non-small cell lung cancer": ["Non-Small Cell Lung Cancer", "Lung Adenocarcinoma"],
    "lung adenocarcinoma": ["Lung Adenocarcinoma", "Non-Small Cell Lung Cancer"],
    "colorectal": ["Colorectal Cancer"],
    "colorectal cancer": ["Colorectal Cancer"],
}

AA_THREE_TO_ONE = {
    "ala": "A",
    "arg": "R",
    "asn": "N",
    "asp": "D",
    "cys": "C",
    "gln": "Q",
    "glu": "E",
    "gly": "G",
    "his": "H",
    "ile": "I",
    "leu": "L",
    "lys": "K",
    "met": "M",
    "phe": "F",
    "pro": "P",
    "ser": "S",
    "thr": "T",
    "trp": "W",
    "tyr": "Y",
    "val": "V",
    "ter": "*",
}


def _json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def _env_value(name: str, default: str = "") -> str:
    """Read environment values, falling back to ignored local env files.

    The MDT CLI is often invoked directly from shell commands that do not source
    `.env` first. Keep credential loading local, explicit, and non-throwing.
    """
    value = os.environ.get(name)
    if value:
        return value
    for env_path in (PROJECT_ROOT / ".env.local", PROJECT_ROOT / ".env"):
        if not env_path.exists():
            continue
        try:
            for line in env_path.read_text(encoding="utf-8").splitlines():
                raw = line.strip()
                if not raw or raw.startswith("#") or "=" not in raw:
                    continue
                key, raw_value = raw.split("=", 1)
                if key.strip() == name:
                    return raw_value.strip().strip('"').strip("'")
        except Exception:
            continue
    return default


def _sanitize_error_text(value: Any) -> str:
    text = str(value or "")
    return re.sub(r"([?&]api_key=)[^&\s)]+", r"\1<redacted>", text, flags=re.IGNORECASE)


def _normalise_drug_alias_key(value: str) -> str:
    return re.sub(r"[\s_\-()（）·.]+", "", (value or "").casefold())


@lru_cache(maxsize=1)
def _load_drug_name_aliases() -> list[dict[str, Any]]:
    if not DRUG_NAME_ALIAS_PATH.exists():
        return []
    try:
        data = json.loads(DRUG_NAME_ALIAS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []
    entries = data.get("entries") if isinstance(data, dict) else []
    return [entry for entry in entries if isinstance(entry, dict)]


def _drug_name_alias_context(drug_name: str) -> dict[str, Any]:
    needle = _normalise_drug_alias_key(drug_name)
    for entry in _load_drug_name_aliases():
        names = [
            entry.get("canonical_name"),
            entry.get("display_name"),
            *(entry.get("aliases") or []),
        ]
        if needle in {_normalise_drug_alias_key(str(name)) for name in names if name}:
            candidates: list[str] = []
            for name in [entry.get("canonical_name"), *(entry.get("aliases") or [])]:
                if name and str(name) not in candidates:
                    candidates.append(str(name))
            warnings = [
                f"Do not confuse {entry.get('canonical_name')} with {name}."
                for name in (entry.get("must_not_confuse_with") or [])
            ]
            return {
                "input_drug_name": drug_name,
                "normalization_status": "matched_alias",
                "canonical_drug_name": entry.get("canonical_name"),
                "display_name": entry.get("display_name"),
                "aliases": entry.get("aliases") or [],
                "aliases_tried": candidates,
                "drug_name_confusion_warnings": warnings,
                "notes": entry.get("notes"),
            }
    return {
        "input_drug_name": drug_name,
        "normalization_status": "no_alias_match",
        "canonical_drug_name": drug_name,
        "display_name": drug_name,
        "aliases": [],
        "aliases_tried": [drug_name],
        "drug_name_confusion_warnings": [],
        "notes": None,
    }


def normalize_drug_name_skill(drug_name: str) -> str:
    """Return canonical English drug name, aliases, and look-alike warnings."""

    context = _drug_name_alias_context(drug_name)
    return _json({
        "status": "success" if context["normalization_status"] == "matched_alias" else "no_hits",
        **context,
    })


def _safe_get(url: str, *, headers: dict[str, str] | None = None, params: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        response = requests.get(url, headers=headers, params=params, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        return {"ok": True, "data": response.json(), "url": response.url}
    except Exception as exc:  # noqa: BLE001 - tool returns typed failures to the agent
        return {"ok": False, "error": str(exc), "url": url}


def _first_text(value: Any) -> str | None:
    if isinstance(value, list) and value:
        return str(value[0])
    if isinstance(value, str):
        return value
    return None


def _extract_oncokb_drugs(payload: dict[str, Any]) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    seen: set[tuple[str, str | None]] = set()

    for treatment in payload.get("treatments") or []:
        drugs = treatment.get("drugs") or []
        drug_names = [d.get("drugName") for d in drugs if isinstance(d, dict) and d.get("drugName")]
        if not drug_names and treatment.get("drugs"):
            drug_names = [str(treatment.get("drugs"))]
        drug_name = " + ".join(drug_names) if drug_names else treatment.get("drugName")
        if not drug_name:
            continue
        level = treatment.get("level") or treatment.get("levelAssociatedCancerType")
        key = (drug_name, level)
        if key in seen:
            continue
        seen.add(key)
        options.append({
            "drug": drug_name,
            "level": level,
            "alterations": treatment.get("alterations"),
            "indication": treatment.get("levelAssociatedCancerType") or treatment.get("cancerType"),
            "description": _compact_text(treatment.get("description") or treatment.get("pmids"), max_chars=700),
            "source": "OncoKB",
        })
    return options


def _compact_text(value: Any, *, max_chars: int = 700) -> str | list[Any] | None:
    """Keep tool output replayable without flooding downstream agent context."""
    if value is None:
        return None
    if isinstance(value, str):
        text = re.sub(r"\s+", " ", value).strip()
        return text[:max_chars] + ("..." if len(text) > max_chars else "")
    return value


def _has_therapeutic_oncokb_content(payload: dict[str, Any]) -> bool:
    return bool(
        payload.get("highestSensitiveLevel")
        or payload.get("highestResistanceLevel")
        or _extract_oncokb_drugs(payload)
    )


def _has_biological_oncokb_annotation(payload: dict[str, Any]) -> bool:
    oncogenic = str(payload.get("oncogenic") or "").strip().lower()
    mutation_effect = payload.get("mutationEffect", {})
    if isinstance(mutation_effect, dict):
        effect = str(mutation_effect.get("knownEffect") or "").strip().lower()
    else:
        effect = str(mutation_effect or "").strip().lower()
    return bool(
        oncogenic not in {"", "unknown", "none", "null"}
        or effect not in {"", "unknown", "none", "null"}
    )


def _classify_oncokb_payload(payload: dict[str, Any]) -> tuple[str, str]:
    if _has_therapeutic_oncokb_content(payload):
        return "therapeutic_annotation", ""
    if _has_biological_oncokb_annotation(payload):
        return "biological_annotation_only", "OncoKB returned oncogenicity/effect annotation but no therapy level/options."
    return "no_oncokb_annotation", "OncoKB returned no therapy level/options and no non-unknown oncogenicity/effect annotation for this query."


@lru_cache(maxsize=1)
def _load_oncokb_variant_aliases() -> list[dict[str, Any]]:
    if not ONCOKB_VARIANT_ALIAS_PATH.exists():
        return []
    try:
        payload = json.loads(ONCOKB_VARIANT_ALIAS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []
    entries = payload.get("entries", [])
    return entries if isinstance(entries, list) else []


def _normalise_variant_alias_key(value: str) -> str:
    text = str(value or "").lower()
    text = _collapse_three_letter_aa_codes(text)
    text = re.sub(r"p\.\(?(.+?)\)?", r"\1", text)
    text = re.sub(r"(mutation|mutant|positive|variant|alteration|突变|阳性|变异)", "", text)
    return re.sub(r"[\s_\-:/(),.;]+", "", text)


def _collapse_three_letter_aa_codes(value: str) -> str:
    aa = "|".join(AA_THREE_TO_ONE)

    def replace(match: re.Match[str]) -> str:
        return AA_THREE_TO_ONE[match.group(1).lower()]

    value = re.sub(rf"\b({aa})(?=\d)", replace, value, flags=re.IGNORECASE)
    value = re.sub(rf"(?<=_)({aa})(?=\d)", replace, value, flags=re.IGNORECASE)
    value = re.sub(rf"(?<=\d)({aa})\b", replace, value, flags=re.IGNORECASE)
    return value


def _normalize_hugo_symbol(gene: str) -> str:
    value = re.sub(r"\s+", "", str(gene or "").strip().upper())
    return GENE_SYMBOL_ALIASES.get(value, value)


def _split_oncokb_candidates(value: str) -> list[str]:
    """Split simple candidate override strings without requiring nested JSON."""
    if not value:
        return []
    return [
        item.strip()
        for item in re.split(r"[;|]", str(value))
        if item.strip()
    ]


def _oncokb_tumor_type_aliases(tumor_type: str, tumor_type_candidates: str = "") -> list[str]:
    """Return deterministic OncoKB tumor-type fallbacks.

    SAs sometimes pass local corpus IDs such as ``nsclc_oncogene``. OncoKB may
    accept the HTTP request but return no levels/options because the tumor type
    is not mapped. Keep the original first for replay, then try known clinical
    aliases until actionable content is found.
    """
    raw = str(tumor_type or "").strip()
    key = re.sub(r"[\s_-]+", " ", raw.lower()).strip()
    mapped = ONCOKB_TUMOR_TYPE_ALIASES.get(key, [])
    values = ([raw] if raw else []) + _split_oncokb_candidates(tumor_type_candidates) + mapped

    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value and value not in seen:
            deduped.append(value)
            seen.add(value)
    return deduped or [raw]


def _curated_oncokb_variant_aliases(gene: str, alteration: str) -> list[str]:
    """Return aliases from the local deterministic synonym table."""
    gene_key = _normalize_hugo_symbol(gene)
    raw_key = _normalise_variant_alias_key(alteration)
    cleaned_key = _normalise_variant_alias_key(_clean_oncokb_protein_change(alteration))
    keys = {raw_key, cleaned_key}

    aliases: list[str] = []
    for entry in _load_oncokb_variant_aliases():
        if str(entry.get("gene", "")).upper() != gene_key:
            continue
        for term in entry.get("match_any") or []:
            term_key = _normalise_variant_alias_key(str(term))
            if term_key and any(term_key in key for key in keys):
                aliases.extend(str(alias) for alias in entry.get("oncokb_protein_changes") or [])
                break
    return aliases


def _oncokb_mutation_aliases(gene: str, alteration: str, alteration_candidates: str = "") -> list[str]:
    """Return deterministic OncoKB protein-change aliases for common clinical terms.

    OncoKB's ``/annotate/mutations/byProteinChange`` endpoint is strict about
    the ``alteration`` string. Per the official API, ``alteration`` means a
    protein change such as ``V600E`` or ``N486_P490del``. Clinical records often
    say "EGFR Del19" or "exon 19 deletion", which may return a syntactically
    successful but non-actionable response. Keep this alias table deliberately
    small and deterministic so tool replay stays explainable.
    """
    raw = _clean_oncokb_protein_change(alteration)

    aliases: list[str] = [raw]
    aliases.extend(_clean_oncokb_protein_change(candidate) for candidate in _split_oncokb_candidates(alteration_candidates))
    aliases.extend(_curated_oncokb_variant_aliases(gene, alteration))

    # Preserve order while removing duplicates/case-exact repeats.
    deduped: list[str] = []
    seen: set[str] = set()
    for item in aliases:
        if item and item not in seen:
            deduped.append(item)
            seen.add(item)
    return deduped


def _clean_oncokb_protein_change(alteration: str) -> str:
    """Normalize common report formatting to OncoKB protein-change syntax.

    This intentionally does not translate DNA-level variants into protein
    changes. If the report only has HGVSg/genomic coordinates, use the matching
    OncoKB endpoint instead of guessing.
    """
    value = re.sub(r"\s+", " ", str(alteration or "")).strip()
    value = re.sub(r"^[A-Z0-9_-]+\s*[: ]\s*", "", value)
    value = re.sub(r"^p\.\(?(.+?)\)?$", r"\1", value, flags=re.IGNORECASE)
    value = _collapse_three_letter_aa_codes(value)
    value = re.sub(r"\s*_\s*", "_", value)
    value = re.sub(r"\s+mutation$", "", value, flags=re.IGNORECASE)
    return value.strip()


def _looks_like_hgvsg(alteration: str) -> bool:
    return bool(re.match(r"^(?:chr)?[0-9XYM]+:g\.", alteration.strip(), flags=re.IGNORECASE))


def _looks_like_genomic_location(alteration: str) -> bool:
    return bool(re.match(r"^(?:chr)?[0-9XYM]+,\d+,\d+,[ACGT-]+,[ACGT-]+$", alteration.strip(), flags=re.IGNORECASE))


def _looks_like_fusion(alteration: str) -> bool:
    text = alteration.strip()
    if re.search(r"\b(fusion|rearrangement|translocation)\b", text, flags=re.IGNORECASE):
        return True
    if re.search(r"(融合|重排|易位)", text):
        return True
    return bool(re.match(r"^[A-Z0-9]+[-:/][A-Z0-9]+$", text))


def _looks_like_cna(alteration: str) -> bool:
    text = alteration.lower()
    if "exon" in text:
        return False
    return bool(
        re.search(r"\b(amplification|amplified|amp|gain|copy[- ]?number|cna|loss|homozygous deletion)\b", text)
        or re.search(r"(扩增|拷贝数|拷贝数变异|拷贝数增加|拷贝数降低|拷贝数缺失)", text)
        or re.search(r"her-?2\s*\(?3\+\)?", text, flags=re.IGNORECASE)
    )


def _parse_oncokb_fusion(gene: str, alteration: str) -> tuple[str, str]:
    cleaned = re.sub(r"\bfusion\b", "", alteration, flags=re.IGNORECASE).strip()
    partners = [part.strip().upper() for part in re.split(r"[-:/]", cleaned) if part.strip()]
    if len(partners) >= 2:
        return partners[0], partners[1]
    gene_key = _normalize_hugo_symbol(gene)
    return gene_key, gene_key


def _copy_number_type(alteration: str) -> str:
    text = alteration.lower()
    copy_number = re.search(r"(?:copy[- ]?number|拷贝数)\s*[=:：]?\s*(\d+(?:\.\d+)?)", text)
    if copy_number and float(copy_number.group(1)) < 1.5:
        return "LOSS"
    if "amp" in text or "gain" in text or "扩增" in text or "增加" in text or "3+" in text:
        return "GAIN" if "gain" in text and "amp" not in text else "AMPLIFICATION"
    if "loss" in text or "降低" in text or "缺失" in text:
        return "LOSS"
    return "DELETION"


def _infer_oncokb_alteration_type(alteration: str, alteration_type: str | None) -> str:
    """Infer the OncoKB query family so agents do not choose endpoints."""
    requested = (alteration_type or "auto").lower().strip()
    if requested and requested not in {"auto", "default"}:
        return requested
    if _looks_like_hgvsg(alteration):
        return "hgvsg"
    if _looks_like_genomic_location(alteration):
        return "genomic"
    if _looks_like_fusion(alteration):
        return "fusion"
    if _looks_like_cna(alteration):
        return "cna"
    return "mutation"


def _oncokb_request_plan(
    gene: str,
    alteration: str,
    tumor_type: str,
    alteration_type: str | None = "auto",
    endpoint_hint: str = "auto",
    alteration_candidates: str = "",
    tumor_type_candidates: str = "",
    reference_genome: str = "",
) -> tuple[str, list[dict[str, Any]]]:
    """Build official OncoKB endpoint params from a clinical biomarker string."""
    gene = _normalize_hugo_symbol(gene)
    raw = alteration.strip()
    tumor_types = _oncokb_tumor_type_aliases(tumor_type, tumor_type_candidates)
    hint = (endpoint_hint or "auto").lower().strip()
    hint_map = {
        "protein": "mutation",
        "protein_change": "mutation",
        "byproteinchange": "mutation",
        "mutation": "mutation",
        "hgvsg": "hgvsg",
        "hgvs_g": "hgvsg",
        "genomic": "genomic",
        "genomic_change": "genomic",
        "bygenomicchange": "genomic",
        "fusion": "fusion",
        "structural": "fusion",
        "structural_variant": "fusion",
        "structuralvariants": "fusion",
        "cna": "cna",
        "copy_number": "cna",
        "copy_number_alteration": "cna",
    }
    if hint not in {"", "auto", "default"}:
        alteration_type = hint_map.get(hint, hint)
    alteration_type = _infer_oncokb_alteration_type(raw, alteration_type)

    def with_reference_genome(params: dict[str, Any]) -> dict[str, Any]:
        if reference_genome:
            params = dict(params)
            params["referenceGenome"] = reference_genome
        return params

    if alteration_type in {"hgvsg", "hgvs_g"} or _looks_like_hgvsg(raw):
        return "/annotate/mutations/byHGVSg", [
            with_reference_genome({"hgvsg": raw, "tumorType": candidate_tumor})
            for candidate_tumor in tumor_types
        ]

    if alteration_type in {"genomic", "genomic_change", "genomiclocation"} or _looks_like_genomic_location(raw):
        return "/annotate/mutations/byGenomicChange", [
            with_reference_genome({"genomicLocation": raw, "tumorType": candidate_tumor})
            for candidate_tumor in tumor_types
        ]

    if alteration_type == "fusion":
        hugo_a, hugo_b = _parse_oncokb_fusion(gene, alteration)
        return "/annotate/structuralVariants", [
            with_reference_genome({
                "hugoSymbolA": hugo_a,
                "hugoSymbolB": hugo_b,
                "tumorType": candidate_tumor,
                "structuralVariantType": "FUSION",
                "isFunctionalFusion": "true",
            })
            for candidate_tumor in tumor_types
        ]

    if alteration_type in {"amplification", "deletion", "gain", "loss", "cna"}:
        return "/annotate/copyNumberAlterations", [
            with_reference_genome({
                "hugoSymbol": gene,
                "copyNameAlterationType": _copy_number_type(alteration),
                "tumorType": candidate_tumor,
            })
            for candidate_tumor in tumor_types
        ]

    return "/annotate/mutations/byProteinChange", [
        with_reference_genome({"hugoSymbol": gene, "alteration": candidate, "tumorType": candidate_tumor})
        for candidate_tumor in tumor_types
        for candidate in _oncokb_mutation_aliases(gene, alteration, alteration_candidates)
    ]


def _format_oncokb_response(
    *,
    payload: dict[str, Any],
    params: dict[str, Any],
    attempted_queries: list[dict[str, Any]] | None = None,
    alias_applied: bool = False,
    normalization_applied: bool = False,
) -> str:
    result_class, empty_reason = _classify_oncokb_payload(payload)
    status = "success" if result_class != "no_oncokb_annotation" else "no_hits"
    return _json({
        "status": status,
        "api_status": "success",
        "source": "OncoKB",
        "result_class": result_class,
        "annotation_status": result_class,
        "empty_result_reason": empty_reason,
        "therapeutic_implications_available": result_class == "therapeutic_annotation",
        "biological_annotation_available": result_class in {"therapeutic_annotation", "biological_annotation_only"},
        "query": params,
        "matched_alteration": params.get("alteration"),
        "alias_applied": alias_applied,
        "normalization_applied": normalization_applied,
        "attempted_queries": attempted_queries or [params],
        "oncogenic": payload.get("oncogenic"),
        "mutation_effect": payload.get("mutationEffect", {}).get("knownEffect") if isinstance(payload.get("mutationEffect"), dict) else payload.get("mutationEffect"),
        "highest_sensitive_level": payload.get("highestSensitiveLevel"),
        "highest_resistance_level": payload.get("highestResistanceLevel"),
        "therapy_options": _extract_oncokb_drugs(payload),
        "raw_summary_keys": sorted(payload.keys())[:30],
    })


def _is_invalid_alteration_string(alteration: str) -> bool:
    if not alteration:
        return True
    text = str(alteration).strip().lower()
    placeholders = {
        "unknown", "not provided", "not detected", "未提供", "未知", "暂缺",
        "野生型", "wildtype", "wild type", "wt", "no mutation", "none", "null",
        "not available", "n/a", "na", "-", "—"
    }
    if text in placeholders:
        return True

    invalid_patterns = [
        r"\bunknown\b",
        r"\bnot\s+provided\b",
        r"\bnot\s+detected\b",
        r"未提供",
        r"未知",
        r"暂缺",
        r"野生型",
        r"\bwildtype\b",
        r"\bwild\s+type\b",
        r"\bnot\s+available\b",
    ]
    for pattern in invalid_patterns:
        if re.search(pattern, text):
            return True

    # IHC/receptor/control-only expressions are not OncoKB molecular
    # alterations. HER2 IHC 3+ may be clinically actionable in breast/gastric
    # workflows, but it should be supported through pathology criteria and
    # disease guidelines unless FISH/ISH/NGS confirms ERBB2 amplification.
    ihc_only_patterns = [
        r"\b(er|pr|hr|mlh1|msh2|msh6|pms2)\s*\(?\s*[+＋-]\s*\)?",
        r"\bher-?2\s*(?:ihc)?\s*\(?\s*(?:0|1\+|2\+|3\+)\s*\)?",
        r"her-?2.*(?:肿瘤部分)?\s*(?:0|1\+|2\+|3\+)",
        r"\b(?:pmmr|dmmr|mss|msi[- ]?h|msi[- ]?l)\b",
        r"微卫星稳定",
    ]
    if any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in ihc_only_patterns):
        return True

    if len(text) > 40 and " " in text:
        return True

    return False


def oncokb_query_skill(
    gene: str,
    alteration: str,
    tumor_type: str,
    alteration_type: str = "auto",
    endpoint_hint: str = "auto",
    alteration_candidates: str = "",
    tumor_type_candidates: str = "",
    reference_genome: str = "",
) -> str:
    """Query OncoKB for one explicit biomarker and return evidence/drug options as JSON.

    Agents should usually provide only gene, raw alteration text, and tumor_type.
    When official OncoKB docs or attempted_queries show a mismatch, agents can
    override with simple strings: endpoint_hint, alteration_candidates, and
    tumor_type_candidates. This avoids nested JSON while preserving flexible
    clinical query repair.
    """

    if _is_invalid_alteration_string(alteration):
        return _json({
            "status": "error",
            "api_status": "not_called",
            "annotation_status": "not_evaluated",
            "reason": "invalid_alteration",
            "message": f"Biomarker alteration '{alteration}' is unknown, missing, descriptive, or invalid; abstaining from OncoKB query.",
            "query": {
                "gene": gene,
                "alteration": alteration,
                "tumor_type": tumor_type,
                "alteration_type": alteration_type,
                "endpoint_hint": endpoint_hint,
                "alteration_candidates": alteration_candidates,
                "tumor_type_candidates": tumor_type_candidates,
                "reference_genome": reference_genome,
            },
        })

    api_key = _env_value("ONCOKB_API_KEY", "")
    if not api_key:
        return _json({
            "status": "error",
            "api_status": "not_called",
            "annotation_status": "not_evaluated",
            "reason": "missing_api_key",
            "message": "ONCOKB_API_KEY is not set; do not infer evidence level from memory.",
            "query": {
                "gene": gene,
                "alteration": alteration,
                "tumor_type": tumor_type,
                "alteration_type": alteration_type,
                "endpoint_hint": endpoint_hint,
                "alteration_candidates": alteration_candidates,
                "tumor_type_candidates": tumor_type_candidates,
                "reference_genome": reference_genome,
            },
        })

    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    endpoint, request_params = _oncokb_request_plan(
        gene,
        alteration,
        tumor_type,
        alteration_type,
        endpoint_hint=endpoint_hint,
        alteration_candidates=alteration_candidates,
        tumor_type_candidates=tumor_type_candidates,
        reference_genome=reference_genome,
    )

    attempted_queries: list[dict[str, Any]] = []
    best_payload: dict[str, Any] | None = None
    best_params: dict[str, Any] | None = None
    last_error: dict[str, Any] | None = None
    for candidate_params in request_params:
        attempted_queries.append(candidate_params)
        result = _safe_get(f"{ONCOKB_BASE_URL}{endpoint}", headers=headers, params=candidate_params)
        if not result["ok"]:
            last_error = result
            continue
        payload = result["data"]
        if best_payload is None:
            best_payload = payload
            best_params = candidate_params
        elif (
            not _has_biological_oncokb_annotation(best_payload)
            and _has_biological_oncokb_annotation(payload)
        ):
            best_payload = payload
            best_params = candidate_params
        if _has_therapeutic_oncokb_content(payload):
            return _format_oncokb_response(
                payload=payload,
                params=candidate_params,
                attempted_queries=attempted_queries,
                alias_applied=candidate_params.get("alteration") != _clean_oncokb_protein_change(alteration),
                normalization_applied=candidate_params.get("alteration") != alteration,
            )
    if best_payload is not None and best_params is not None:
        return _format_oncokb_response(
            payload=best_payload,
            params=best_params,
            attempted_queries=attempted_queries,
            alias_applied=best_params.get("alteration") != _clean_oncokb_protein_change(alteration),
            normalization_applied=best_params.get("alteration") != alteration,
        )
    return _json({
        "status": "error",
        "api_status": "error",
        "annotation_status": "not_evaluated",
        "reason": "api_failure",
        "error": (last_error or {}).get("error"),
        "query": request_params[0] if request_params else {},
        "attempted_queries": attempted_queries,
    })


def drug_label_lookup_skill(drug_name: str) -> str:
    """Lookup drug label safety information from DailyMed, falling back to openFDA."""

    alias_context = _drug_name_alias_context(drug_name)
    label: dict[str, Any] = {
        "status": "no_hits",
        "source": "DailyMed/openFDA",
        "drug_name": alias_context["canonical_drug_name"],
        "input_drug_name": drug_name,
        "canonical_drug_name": alias_context["canonical_drug_name"],
        "display_name": alias_context["display_name"],
        "aliases_tried": alias_context["aliases_tried"],
        "drug_name_confusion_warnings": alias_context["drug_name_confusion_warnings"],
        "monitoring_labs": [],
        "safety_sections": {},
    }

    for candidate in alias_context["aliases_tried"]:
        daily = _safe_get(f"{DAILYMED_BASE_URL}/spls.json", params={"drug_name": candidate})
        if not daily["ok"]:
            continue
        data = daily["data"]
        spls = data.get("data") or []
        if not spls:
            continue
        setid = spls[0].get("setid")
        label.update({
            "status": "success",
            "source": "DailyMed",
            "queried_drug_name": candidate,
            "setid": setid,
            "title": spls[0].get("title"),
        })
        detail = _safe_get(f"{DAILYMED_BASE_URL}/spls/{setid}.json") if setid else {"ok": False}
        if detail.get("ok"):
            sections = detail["data"].get("data", {}).get("sections") or []
            wanted = {
                "BOXED WARNING": "boxed_warning",
                "WARNINGS AND PRECAUTIONS": "warnings_precautions",
                "ADVERSE REACTIONS": "adverse_reactions",
                "DOSAGE AND ADMINISTRATION": "dosage_administration",
                "USE IN SPECIFIC POPULATIONS": "special_populations",
            }
            for section in sections:
                title = (section.get("title") or "").upper()
                for marker, key in wanted.items():
                    if marker in title and key not in label["safety_sections"]:
                        text = re.sub(r"\s+", " ", section.get("text") or "")[:1600]
                        label["safety_sections"][key] = text
            label["monitoring_labs"] = _infer_monitoring_labs(label["safety_sections"])
        return _json(label)

    last_error: str | None = None
    for candidate in alias_context["aliases_tried"]:
        search = f'openfda.generic_name:"{candidate}" OR openfda.brand_name:"{candidate}" OR openfda.substance_name:"{candidate}"'
        fda = _safe_get(OPENFDA_LABEL_URL, params={"search": search, "limit": 1})
        if not fda["ok"]:
            last_error = fda["error"]
            continue
        results = fda["data"].get("results") or []
        if not results:
            continue
        item = results[0]
        sections = {
            "boxed_warning": _first_text(item.get("boxed_warning")),
            "warnings_precautions": _first_text(item.get("warnings_and_precautions")),
            "adverse_reactions": _first_text(item.get("adverse_reactions")),
            "dosage_administration": _first_text(item.get("dosage_and_administration")),
        }
        sections = {k: re.sub(r"\s+", " ", v)[:1600] for k, v in sections.items() if v}
        label.update({
            "status": "success",
            "source": "openFDA drug label",
            "queried_drug_name": candidate,
            "safety_sections": sections,
            "monitoring_labs": _infer_monitoring_labs(sections),
        })
        return _json(label)
    if last_error:
        label.update({"status": "error", "reason": "api_failure", "error": last_error})
    return _json(label)


def _infer_monitoring_labs(sections: dict[str, str]) -> list[str]:
    text = " ".join(sections.values()).lower()
    labs: list[str] = []
    checks = [
        ("platelet", "platelets/CBC"),
        ("neutrop", "CBC with differential"),
        ("hemoglobin", "CBC"),
        ("hepatic", "liver function tests"),
        ("alt", "ALT/AST/bilirubin"),
        ("ast", "ALT/AST/bilirubin"),
        ("renal", "serum creatinine/eGFR"),
        ("creatinine", "serum creatinine/eGFR"),
        ("qt", "ECG/QTc and electrolytes"),
        ("interstitial lung", "pulmonary symptoms/ILD assessment"),
        ("pneumonitis", "pulmonary symptoms/pneumonitis assessment"),
    ]
    for needle, lab in checks:
        if needle in text and lab not in labs:
            labs.append(lab)
    return labs


def clinical_trials_search_skill(
    condition: str,
    biomarker: str | None = None,
    drug: str | None = None,
    recruiting_only: bool = True,
    max_results: int = 5,
) -> str:
    """Search ClinicalTrials.gov v2 for investigational molecular options."""

    term_parts = [p for p in [biomarker, drug, "brain metastases"] if p]
    params: dict[str, Any] = {
        "query.cond": condition,
        "pageSize": max(1, min(max_results, 10)),
        "format": "json",
    }
    if term_parts:
        params["query.term"] = " ".join(term_parts)
    if recruiting_only:
        params["filter.overallStatus"] = "RECRUITING,NOT_YET_RECRUITING"

    result = _safe_get(CLINICALTRIALS_V2_URL, params=params)
    if not result["ok"]:
        return _json({"status": "error", "reason": "api_failure", "error": result["error"], "query": params})

    trials: list[dict[str, Any]] = []
    for study in (result["data"].get("studies") or [])[:max_results]:
        protocol = study.get("protocolSection", {})
        ident = protocol.get("identificationModule", {})
        status = protocol.get("statusModule", {})
        design = protocol.get("designModule", {})
        arms = protocol.get("armsInterventionsModule", {})
        conditions = protocol.get("conditionsModule", {})
        contacts = protocol.get("contactsLocationsModule", {})
        trials.append({
            "nct_id": ident.get("nctId"),
            "title": ident.get("briefTitle"),
            "overall_status": status.get("overallStatus"),
            "phase": design.get("phases"),
            "conditions": conditions.get("conditions"),
            "interventions": [
                i.get("name") for i in arms.get("interventions", [])
                if isinstance(i, dict) and i.get("name")
            ][:8],
            "locations": [
                loc.get("country") for loc in contacts.get("locations", [])
                if isinstance(loc, dict) and loc.get("country")
            ][:5],
        })

    return _json({
        "status": "success",
        "source": "ClinicalTrials.gov",
        "query": params,
        "trials": trials,
    })


def cns_drug_db_skill(drug_name: str) -> str:
    """Lookup curated CNS penetration data for one systemic drug."""

    alias_context = _drug_name_alias_context(drug_name)
    if not CNS_DRUG_DB_PATH.exists():
        return _json({"status": "error", "reason": "db_missing", "drug_name": drug_name, **alias_context})
    try:
        data = json.loads(CNS_DRUG_DB_PATH.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return _json({"status": "error", "reason": "db_parse_error", "error": str(exc), "drug_name": drug_name, **alias_context})

    match_key = None
    matched_input = None
    for candidate in alias_context["aliases_tried"]:
        needle = re.sub(r"[\s_-]+", "", candidate.lower())
        for key in data:
            normalized = re.sub(r"[\s_-]+", "", key.lower())
            if needle in normalized or normalized in needle:
                match_key = key
                matched_input = candidate
                break
        if match_key:
            break
    if not match_key:
        return _json({
            "status": "no_hits",
            "drug_name": alias_context["canonical_drug_name"],
            **alias_context,
            "message": "No curated CNS penetration entry; route to PubMed PK search.",
        })
    entry = data[match_key]
    return _json({
        "status": "success",
        "source": "local_cns_penetration_db",
        "drug_name": match_key,
        "queried_drug_name": matched_input,
        **alias_context,
        "drug_class": entry.get("drug_class"),
        "csf_plasma_ratio": entry.get("csf_plasma_ratio"),
        "csf_plasma_ratio_range": entry.get("csf_plasma_ratio_range"),
        "csf_penetration": entry.get("csf_penetration"),
        "cns_penetration_rating": entry.get("cns_penetration_rating"),
        "cns_orr_percent": entry.get("cns_orr_percent"),
        "cns_dcr_percent": entry.get("cns_dcr_percent"),
        "cns_pfs_improvement": entry.get("cns_pfs_improvement"),
        "cns_pfs_months": entry.get("cns_pfs_months"),
        "key_study": entry.get("key_study"),
        "evidence_level": entry.get("evidence_level"),
        "pmid": entry.get("pmid", []),
        "mechanism": entry.get("mechanism"),
        "last_reviewed": entry.get("last_reviewed"),
        "note": entry.get("note"),
    })


def _pubmed_search_single(query: str, max_results: int = 5) -> str:
    """Search one PubMed query and return compact PMID/title/abstract metadata."""

    ncbi_api_key = _env_value("NCBI_API_KEY")
    ncbi_email = _env_value("NCBI_EMAIL", "research@tiantan.edu.cn")
    params = {
        "db": "pubmed",
        "term": query,
        "retmode": "json",
        "retmax": max(1, min(max_results, 10)),
        "sort": "relevance",
        "tool": "tiantan_agent",
        "email": ncbi_email,
    }
    if ncbi_api_key:
        params["api_key"] = ncbi_api_key
    search = _safe_get(f"{NCBI_EUTILS}/esearch.fcgi", params=params)
    if not search["ok"]:
        return _json({
            "status": "error",
            "reason": "api_failure",
            "error": _sanitize_error_text(search["error"]),
            "query": query,
            "api_key_used": bool(ncbi_api_key),
        })

    esearch = search["data"].get("esearchresult", {})
    ids = esearch.get("idlist", [])
    query_translation = esearch.get("querytranslation")
    total_count = int(esearch.get("count") or 0)
    common = {
        "status": "success",
        "source": "PubMed",
        "query": query,
        "query_translation": query_translation,
        "sort": "relevance",
        "total_count": total_count,
        "pmid_ranked_list": ids,
        "api_key_used": bool(ncbi_api_key),
    }
    if not ids:
        return _json({**common, "articles": []})

    fetch_result = _pubmed_fetch_articles_by_pmids(ids)
    if fetch_result.get("status") == "error":
        return _json({
            **common,
            "status": "partial",
            "pmids": ids,
            "error": fetch_result.get("error"),
        })
    articles = fetch_result.get("articles") or []

    ranked_articles = _score_pubmed_articles(query=query, articles=articles, pmid_ranked_list=ids)
    return _json({**common, "articles": ranked_articles})


def _pubmed_fetch_articles_by_pmids(pmids: list[str]) -> dict[str, Any]:
    """Shared PubMed EFetch implementation for search results and exact PMID replay."""

    ncbi_api_key = _env_value("NCBI_API_KEY")
    ncbi_email = _env_value("NCBI_EMAIL", "research@tiantan.edu.cn")
    params = {
        "db": "pubmed",
        "id": ",".join(pmids),
        "retmode": "xml",
        "rettype": "abstract",
        "tool": "tiantan_agent",
        "email": ncbi_email,
    }
    if ncbi_api_key:
        params["api_key"] = ncbi_api_key

    try:
        response = requests.get(
            f"{NCBI_EUTILS}/efetch.fcgi",
            params=params,
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        articles = _parse_pubmed_xml(response.text)
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "error",
            "reason": "api_failure",
            "source": "PubMed",
            "requested_pmids": pmids,
            "error": _sanitize_error_text(exc),
            "api_key_used": bool(ncbi_api_key),
        }
    return {
        "status": "success",
        "source": "PubMed",
        "requested_pmids": pmids,
        "articles": articles,
        "api_key_used": bool(ncbi_api_key),
    }


def pubmed_search_skill(
    queries: list[str],
    max_results_per_query: int = 5,
) -> str:
    """Run bounded PubMed query fanout and deduplicate articles by PMID.

    Agent-facing usage is `pubmed_search_skill(queries=[...],
    max_results_per_query=5)`.
    """

    normalized_queries: list[str] = []
    for query in queries or []:
        text = str(query or "").strip()
        if text and text not in normalized_queries:
            normalized_queries.append(text)
    normalized_queries = normalized_queries[:5]
    if not normalized_queries:
        return _json({
            "status": "error",
            "reason": "empty_queries",
            "message": "Provide at least one PubMed query variant.",
            "queries": [],
        })

    per_query_results: list[dict[str, Any]] = []
    article_by_pmid: dict[str, dict[str, Any]] = {}
    query_hits_by_pmid: dict[str, list[dict[str, Any]]] = {}
    api_key_used = False

    for query in normalized_queries:
        result = json.loads(_pubmed_search_single(query=query, max_results=max_results_per_query))
        api_key_used = api_key_used or bool(result.get("api_key_used"))
        per_query_results.append({
            "query": query,
            "status": result.get("status"),
            "total_count": result.get("total_count"),
            "query_translation": result.get("query_translation"),
            "pmid_ranked_list": result.get("pmid_ranked_list") or [],
            "error": result.get("error"),
        })
        for article in result.get("articles") or []:
            pmid = str(article.get("pmid") or "")
            if not pmid:
                continue
            hit = {
                "query": query,
                "pubmed_rank": article.get("pubmed_rank"),
                "deterministic_relevance_score": article.get("deterministic_relevance_score"),
                "match_reasons": article.get("match_reasons") or [],
            }
            query_hits_by_pmid.setdefault(pmid, []).append(hit)
            current = article_by_pmid.get(pmid)
            if current is None or float(article.get("deterministic_relevance_score") or 0) > float(current.get("deterministic_relevance_score") or 0):
                article_by_pmid[pmid] = article

    deduped_articles: list[dict[str, Any]] = []
    for pmid, article in article_by_pmid.items():
        hits = query_hits_by_pmid.get(pmid, [])
        best_score = max(float(hit.get("deterministic_relevance_score") or 0) for hit in hits)
        query_coverage_bonus = min(len(hits), 3) * 0.5
        merged = {
            **article,
            "query_hits": hits,
            "query_variant_count": len(hits),
            "batch_relevance_score": round(best_score + query_coverage_bonus, 3),
        }
        deduped_articles.append(merged)

    deduped_articles.sort(
        key=lambda item: (
            -float(item.get("batch_relevance_score") or 0),
            int(item.get("pubmed_rank") or 999),
        )
    )
    query_statuses = [str(item.get("status") or "") for item in per_query_results]
    if all(status == "error" for status in query_statuses):
        batch_status = "error"
        batch_reason = "all_query_variants_failed"
    elif any(status in {"error", "partial"} for status in query_statuses):
        batch_status = "partial"
        batch_reason = "some_query_variants_failed"
    else:
        batch_status = "success"
        batch_reason = None
    return _json({
        "status": batch_status,
        "reason": batch_reason,
        "source": "PubMed",
        "queries": normalized_queries,
        "max_results_per_query": max_results_per_query,
        "api_key_used": api_key_used,
        "per_query_results": per_query_results,
        "deduped_pmid_list": [article.get("pmid") for article in deduped_articles],
        "articles": deduped_articles,
    })


def pubmed_fetch_pmids_skill(pmids: list[str]) -> str:
    """Fetch exact PubMed records by PMID for deterministic citation replay.

    This is intentionally separate from keyword search. It is used when a local
    curated database provides PMID pointers that must be verified before an
    agent treats the local value as usable clinical evidence.
    """

    requested_pmids: list[str] = []
    for pmid in pmids or []:
        text = re.sub(r"\D+", "", str(pmid or ""))
        if text and text not in requested_pmids:
            requested_pmids.append(text)
    requested_pmids = requested_pmids[:20]
    if not requested_pmids:
        return _json({
            "status": "error",
            "reason": "empty_pmids",
            "message": "Provide at least one PMID.",
            "requested_pmids": [],
        })

    fetch_result = _pubmed_fetch_articles_by_pmids(requested_pmids)
    if fetch_result.get("status") == "error":
        return _json({
            "status": "error",
            "reason": "api_failure",
            "source": "PubMed",
            "requested_pmids": requested_pmids,
            "error": fetch_result.get("error"),
            "api_key_used": bool(fetch_result.get("api_key_used")),
        })
    articles = fetch_result.get("articles") or []

    found_pmids = [str(article.get("pmid")) for article in articles if article.get("pmid")]
    missing_pmids = [pmid for pmid in requested_pmids if pmid not in found_pmids]
    return _json({
        "status": "success" if articles else "no_hits",
        "source": "PubMed",
        "requested_pmids": requested_pmids,
        "found_pmids": found_pmids,
        "missing_pmids": missing_pmids,
        "articles": articles,
        "api_key_used": bool(fetch_result.get("api_key_used")),
    })

def _query_rank_terms(query: str) -> list[str]:
    stopwords = {
        "and", "or", "the", "with", "for", "from", "patient", "patients",
        "cancer", "tumor", "tumour", "neoplasm", "neoplasms",
    }
    terms: list[str] = []
    for token in re.findall(r"[a-zA-Z0-9]+", query.casefold()):
        if len(token) < 3 or token in stopwords:
            continue
        if token not in terms:
            terms.append(token)
    return terms[:12]


def _score_pubmed_articles(
    *,
    query: str,
    articles: list[dict[str, Any]],
    pmid_ranked_list: list[str],
) -> list[dict[str, Any]]:
    rank_by_pmid = {pmid: index + 1 for index, pmid in enumerate(pmid_ranked_list)}
    query_terms = _query_rank_terms(query)
    query_lower = query.casefold()
    query_mentions_cns = any(term in query_lower for term in ["cns", "brain", "metast"])

    scored: list[dict[str, Any]] = []
    for article in articles:
        title = str(article.get("title") or "")
        abstract = str(article.get("abstract_snippet") or "")
        text = f"{title} {abstract}".casefold()
        title_lower = title.casefold()
        score = 0.0
        reasons: list[str] = []
        exclusions: list[str] = []

        for term in query_terms:
            if term in title_lower:
                score += 3.0
                reasons.append(f"title_match:{term}")
            elif term in text:
                score += 1.0
                reasons.append(f"abstract_match:{term}")

        if query_mentions_cns and any(term in text for term in ["brain metast", "cns", "intracranial"]):
            score += 3.0
            reasons.append("cns_context_match")
        elif query_mentions_cns:
            exclusions.append("no_explicit_cns_context_in_title_or_abstract")

        if any(term in text for term in ["phase 1", "phase i", "phase 2", "phase ii", "phase 3", "phase iii", "trial", "randomized", "cohort"]):
            score += 2.0
            reasons.append("clinical_study_marker")
        if any(term in text for term in ["review", "guideline", "consensus"]):
            score += 1.0
            reasons.append("review_or_guideline_marker")

        year_raw = article.get("year")
        if year_raw and str(year_raw).isdigit():
            year = int(str(year_raw))
            if year >= 2020:
                score += 1.0
                reasons.append("recent_2020_or_later")
            elif year < 2010:
                exclusions.append("older_than_2010")

        pubmed_rank = rank_by_pmid.get(str(article.get("pmid") or ""), len(pmid_ranked_list) + 1)
        pubmed_rank_bonus = max(0.0, 1.0 - ((pubmed_rank - 1) / max(len(pmid_ranked_list), 1)))
        score += pubmed_rank_bonus
        reasons.append(f"pubmed_rank_bonus:{pubmed_rank_bonus:.2f}")

        scored.append({
            **article,
            "pubmed_rank": pubmed_rank,
            "deterministic_relevance_score": round(score, 3),
            "match_reasons": reasons[:12],
            "exclusion_reasons": exclusions[:6],
        })

    return sorted(
        scored,
        key=lambda item: (-float(item.get("deterministic_relevance_score") or 0), int(item.get("pubmed_rank") or 999)),
    )


def _parse_pubmed_xml(xml_text: str) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_text)
    articles: list[dict[str, Any]] = []
    for article in root.findall(".//PubmedArticle"):
        pmid = article.findtext(".//PMID")
        title = "".join(article.findtext(".//ArticleTitle") or "No title")
        journal = article.findtext(".//Journal/Title")
        year = article.findtext(".//PubDate/Year")
        abstract_parts = [t.text or "" for t in article.findall(".//Abstract/AbstractText")]
        articles.append({
            "pmid": pmid,
            "title": re.sub(r"\s+", " ", title),
            "journal": journal,
            "year": year,
            "abstract_snippet": re.sub(r"\s+", " ", " ".join(abstract_parts))[:1200],
            "doi": article.findtext(".//ArticleId[@IdType='doi']"),
        })
    return articles
