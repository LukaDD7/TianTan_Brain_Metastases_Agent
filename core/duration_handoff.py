"""Deterministic handoff checks for high-impact treatment-duration evidence.

These checks identify missing source use; they never invent a number, demand an
unavailable study, or decide whether two populations are clinically comparable.
"""
import json
import re


_DURATION_RE = re.compile(
    r"(?:CNS[- ]?PFS|PFS|DOR|无进展生存|缓解持续|治疗时长|暴露时长|事件间隔|疗效持续)"
    r"|(?:\bOS\b|总生存)"
    r"|(?:\d+(?:\.\d+)?\s*(?:个月|months?|月)\b)", re.IGNORECASE)
_OUTCOME_RE = re.compile(
    r"(?:CNS[- ]?PFS|PFS|DOR|无进展生存|缓解持续|\bOS\b|总生存|"
    r"progression[- ]free survival|duration of response|overall survival)", re.IGNORECASE)
_EXPOSURE_RE = re.compile(r"(?:time to (?:first )?onset|median (?:treatment|exposure) (?:time|duration)|不良事件.*(?:发生|起病))", re.IGNORECASE)
_NUMERIC_DURATION_RE = re.compile(
    _OUTCOME_RE.pattern + r"[^。；\n]{0,80}?\d+(?:\.\d+)?\s*(?:个月|months?)", re.IGNORECASE)
_CLINICAL_FIELDS = (
    "systemic_therapy_recommendation", "mdt_consensus", "treatment_options",
    "missing_data_that_changes_decision", "overall_confidence", "quality_limitations",
)


def _endpoint_values(searchable: str) -> list[tuple[str, str]]:
    """Keep the outcome label attached to its value for conservative matching."""
    values = []
    for match in re.finditer(
        r"(CNS[- ]?PFS|PFS|DOR|无进展生存|缓解持续|总生存|progression[- ]free survival|duration of response|overall survival)"
        r"[^。；\n]{0,80}?(\d+(?:\.\d+)?\s*(?:个月|months?))", searchable, re.IGNORECASE):
        endpoint, value = match.groups()
        if (endpoint, value) not in values:
            values.append((endpoint, value))
    return values


def _clinical_uses_endpoint_value(clinical_text: str, endpoint: str, value: str) -> bool:
    """Do not accept a different endpoint that happens to share the same median."""
    endpoint_synonyms = {
        'pfs': r'(?:PFS|无进展生存|progression[- ]free survival|中位PFS)',
        'cns-pfs': r'(?:CNS[- ]?PFS)',
        'dor': r'(?:DOR|缓解持续|duration of response)',
        'os': r'(?:\bOS\b|总生存|overall survival)',
    }
    label = endpoint.lower().replace(' ', '-')
    if label == 'progression-free-survival':
        label = 'pfs'
    if label.startswith('cns'):
        label = 'cns-pfs'
    endpoint_re = endpoint_synonyms.get(label)
    if not endpoint_re:
        return False
    for match in re.finditer(re.escape(value).replace(r'\ ', r'\s+'), clinical_text, re.IGNORECASE):
        context = clinical_text[max(0, match.start() - 100):match.end()]
        if re.search(endpoint_re, context, re.IGNORECASE):
            return True
    # Normalize month units only after extracting the source value. The
    # endpoint label remains required, so an OS value cannot close PFS.
    value_number = re.match(r"(\d+(?:\.\d+)?)", value)
    if not value_number:
        return False
    for match in re.finditer(re.escape(value_number.group(1)), clinical_text):
        context = clinical_text[max(0, match.start() - 100):match.end()]
        suffix = clinical_text[match.end():match.end() + 10].lstrip()
        if re.match(r"(?:个月|月|months?)", suffix, re.IGNORECASE) and re.search(endpoint_re, context, re.IGNORECASE):
            return True
    return False


def duration_handoff_gaps(report: dict, citations: list[dict], audit_result: dict | None = None) -> list[dict]:
    """Return source duration claims missing from the active report or its text.

    A positive source with a truncated binding is not promoted as valid evidence.
    The independent auditor's explicit unsupported/not-applicable finding wins;
    the SA must repair that source before the chair can safely carry the value.
    """
    if not isinstance(report, dict):
        return []
    assessment = report.get("systemic_assessment") or {}
    active_ids = {c.get("claim_id") or c.get("source_claim_id") for c in report.get("claim_citations") or []}
    rejected = {
        claim_id: finding
        for finding in (audit_result or {}).get("clinical_findings") or []
        if (finding.get("semantic_support") in {"unsupported", "not_applicable"}
            or finding.get("patient_applicability") == "not_applicable")
        for claim_id in finding.get("evidence_ids") or []
    }
    rejected.update({
        claim_id: finding
        for finding in assessment.get("audit_findings") or []
        if (finding.get("semantic_support") in {"unsupported", "not_applicable"}
            or finding.get("patient_applicability") == "not_applicable")
        for claim_id in finding.get("evidence_ids") or []
    })
    clinical_text = json.dumps({key: report.get(key) for key in _CLINICAL_FIELDS}, ensure_ascii=False)
    gaps = []
    for source in citations:
        claim_id = source.get("claim_id")
        if not claim_id or claim_id in rejected:
            continue
        searchable = str(source.get("claim") or "")
        if _EXPOSURE_RE.search(searchable) and not re.search(r"(?:中位|median\s+)(?:PFS|DOR|OS|progression[- ]free survival|duration of response)", searchable, re.IGNORECASE):
            continue
        if not _NUMERIC_DURATION_RE.search(searchable):
            continue
        alignment = next((row for row in assessment.get("evidence_alignment") or [] if row.get("claim_id") == claim_id), {})
        if alignment.get("evidence_type") not in {None, "clinical_cns_outcome", "systemic_outcome"}:
            continue
        if alignment.get("semantic_support_status") not in {None, "direct", "partial"}:
            continue
        if alignment.get("patient_applicability") not in {None, "applicable", "extrapolated", "uncertain"}:
            continue
        # Independent auditor rejection stays visible; the chair must not be
        # forced to reinstate a source that failed execution/semantic review.
        # A claim may summarize several endpoints; numeric identity and
        # endpoint boundaries must be visible, not merely the word PFS.
        values = _endpoint_values(searchable)
        if any(not _clinical_uses_endpoint_value(clinical_text, endpoint, value) for endpoint, value in values):
            gaps.append({
                "finding_id": "duration_handoff_" + str(claim_id), "claim_id": claim_id,
                "source_agent": source.get("source_agent"), "evidence_type": alignment.get("evidence_type", "outcome_claim"),
                "already_cited": claim_id in active_ids,
                "instruction": (
                    f"Duration/outcome source claim {claim_id} is {'cited but its exact endpoint/value is not visible in the clinical text' if claim_id in active_ids else 'not in the active report citations'}. "
                    "Review its exact endpoint, population, regimen and CNS limits in the SA evidence map. "
                    "Either carry its numerical result with the corresponding REF-X in the relevant option/rationale "
                    "and an active citation, or explicitly state why it is not applicable to this decision. "
                    "Preserve any PFS/DOR/OS distinction; do not infer a personal expiry date or invent a replacement number."
                ),
            })
    return gaps
