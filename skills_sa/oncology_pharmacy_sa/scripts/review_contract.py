"""Source identity, observed workflow checks, and scalar pharmacy label adapter."""
from __future__ import annotations

from copy import deepcopy
import json
import re

from core.clinical_output_admission import valid_clinical_output
from core.evidence_receipts import digest, validate_receipt
from core.pharmacy_execution_ledger import execution_body_present
from core.specialist_output_hydration import iter_specialist_claim_collections
from skills.evidence_reliability.scripts.handoff import envelope, receipt_handle
from schemas.pharmacy import PharmacyAssessment, WorkflowReviewFinding, WorkflowValidation

PHARMACY_AGENT = "oncology-pharmacy-specialist"
FACT_PARAMETERS = {"current_medications", "neutrophils", "platelets", "renal_function",
                   "hepatic_function", "prior_toxicity", "patient_preferences"}


def pharmacy_label_lookup(drug_name: str, expected_route: str = "", required_sections: str = "dosage_administration,warnings_precautions", jurisdiction: str = "") -> str:
    """Read label bodies; sections are comma-separated scalar names, not JSON."""
    from skills.molecular_evidence_tools.scripts.api_tools import drug_label_lookup_skill
    sections = [s.strip() for s in required_sections.split(",") if s.strip()]
    return drug_label_lookup_skill(drug_name, expected_route or None, sections or None, jurisdiction or None)


# These are the pharmacy decision inputs, not a second clinical summary. In
# particular, do not replace source options, components, doses or fact_refs with
# an LLM-written digest: their exact identities are checked by validate_review.
_CLINICAL_PROJECTIONS = {
    "imaging-specialist": (
        "reasoning", "max_diameter_cm", "lesion_count", "location_details",
        "hemorrhage_present", "local_rejected_alternatives",
    ),
    "molecular-pathology-specialist": (
        "oncokb_evidence_level", "variant_details", "further_testing_required",
        "testing_priority", "therapy_options", "drug_safety_disclosures",
        "local_rejected_alternatives",
    ),
    "primary-oncology-specialist": (
        "primary_tumor_type", "histology", "systemic_control_status", "kps_score",
        "treatment_line", "treatment_line_certainty", "treatment_line_summary",
        "candidate_drug_list", "local_rejected_alternatives", "systemic_assessment",
        "cns_exposure_assessment",
    ),
    "neurosurgery-specialist": (
        "surgical_urgency", "surgical_goal", "anesthesia_risk_asa",
        "bleeding_risk_concern", "medication_holding", "local_rejected_alternatives",
    ),
    "radiation-oncology-specialist": (
        "radiation_modality", "dose_fractionation", "recommended_regimens",
        "historical_treatments", "local_rejected_alternatives",
    ),
}


def _citation_digest(claim):
    """Keep semantic claim text and read identity, not replay/audit payload bulk."""
    if not isinstance(claim, dict):
        return {"unexpected_citation_shape": str(claim)}
    return {key: claim.get(key) for key in (
        "claim_id", "evidence_handle", "evidence_receipt_id", "claim", "citation",
        "evidence_level", "citation_type", "source_agent",
    )}


def _project_clinical_output(row):
    agent = row.get("agent")
    output = row.get("output") or {}
    projected = {key: deepcopy(output[key]) for key in _CLINICAL_PROJECTIONS.get(agent, ())
                 if key in output}
    for key, value in output.items():
        if key.endswith("_citations") and isinstance(value, list):
            projected[key] = [_citation_digest(claim) for claim in value]
    if agent == "primary-oncology-specialist":
        assessment = projected.get("systemic_assessment") or {}
        # These six strings repeat the linked source claims and applicability
        # notes. The claims themselves remain available by evidence_handle;
        # all actual options, safety conditions and decision gaps stay verbatim.
        if isinstance(assessment, dict):
            assessment.pop("evidence_alignment", None)
            assessment.pop("coverage_review", None)
    if agent == "neurosurgery-specialist":
        projected["surgical_rationale"] = [_citation_digest(claim) for claim in output.get("surgical_rationale", [])]
    return {
        "agent": agent, "output_id": row.get("output_id"),
        "revision": row.get("source_revision", 0), "status": row.get("status"),
        "output": projected,
    }


def _receipt_drug_names(receipt, body):
    """Use executed arguments and source identity, not claim-text inference."""
    try:
        arguments = json.loads(receipt.get("tool_args_json") or "{}")
    except (TypeError, ValueError):
        arguments = {}
    if not isinstance(arguments, dict):
        arguments = {}
    identity = body.get("identity") or {}
    if not isinstance(identity, dict):
        identity = {}
    names = [identity.get("canonical_name"), body.get("canonical_drug_name")]
    for key in ("drug_name", "medications", "medication_list", "drugs"):
        value = arguments.get(key)
        names.extend(value if isinstance(value, list) else [value])
    return {str(name).strip().casefold() for name in names
            if isinstance(name, str) and name.strip()}


def _task_drug_names(tasks, outputs=None):
    """Resolve explicit task-to-drug links from the structured clinical Output.

    Free-text finding prose is not a reliable drug registry. Use option
    components, obligation component identities, and actual citation text;
    absence of a match remains an unknown identity, not a clinical conclusion.
    """
    outputs = outputs or []
    pharmacy = next((row.get("output") or {} for row in outputs
                     if row.get("agent") == PHARMACY_AGENT), {})
    assessment = pharmacy.get("pharmacy_assessment") or {}
    obligations = assessment.get("evidence_obligations") or []
    primary = next((row.get("output") or {} for row in outputs
                    if row.get("agent") == "primary-oncology-specialist"), {})
    options = ((primary.get("systemic_assessment") or {}).get("systemic_options") or [])
    option_drugs = {component.get("drug_name") for option in options
                    for component in option.get("components") or []
                    if component.get("drug_name")}
    obligation_drugs = {name for row in obligations for name in [
        row.get("canonical_drug"), row.get("drug_or_regimen"),
        *(row.get("regimen_components") or [])] if name}
    candidates = option_drugs | obligation_drugs
    names = set()
    for task in tasks or []:
        target = str(task.get("target_field") or "")
        if target.startswith("pharmacy_assessment."):
            target = target.split(".", 1)[1]
        if target.startswith("evidence_obligations."):
            obligation_id = target.split(".", 1)[1]
            selected = [row for row in obligations if row.get("obligation_id") == obligation_id]
            names.update(name for row in selected for name in [
                row.get("canonical_drug"), row.get("drug_or_regimen"),
                *(row.get("regimen_components") or [])] if name)
        elif target in {"option_reviews", "evidence_support_matrix", "pharmacy_assessment"}:
            names.update(option_drugs)
        elif target.startswith("ph_"):
            claim = next((row for row in pharmacy.get("pharmacy_citations") or []
                          if row.get("claim_id") == target), {})
            text = str(claim.get("claim") or "").casefold()
            names.update(name for name in candidates if name.casefold() in text)
    return names


def pharmacy_receipt_index(receipts, tasks=None, task_drugs=None, outputs=None):
    """Small discovery metadata; full text requires an executed receipt read.

    Initial calls retain a compact directory of actual source/read identities.
    A revision retains task drug sources, their reads and explicitly cited read
    handles. Unknown identities remain discoverable with list_run_receipts;
    a missing projection is never evidence that a source does not exist.
    """
    bodies = {}
    for row in receipts or []:
        try:
            body = json.loads(row.get("result_json") or "{}")
        except (TypeError, ValueError):
            body = {}
        bodies[row.get("receipt_id")] = body if isinstance(body, dict) else {}
    targets = set()
    if task_drugs is not None or tasks is not None:
        from skills.evidence_reliability.scripts.identity import drug_key
        task_drugs = set(task_drugs or []) | _task_drug_names(tasks, outputs)
        targets = {drug_key(name)[0] for name in task_drugs if drug_key(name)[0]}
    if tasks is not None or targets:
        handles = set()
        for task in tasks or []:
            handles.update(re.findall(
                r"\bE[0-9a-f]{16}(?::(?:section|hit):[\w.-]+)?",
                json.dumps(task, ensure_ascii=False)))
        selected = {receipt_handle(row): row["receipt_id"] for row in receipts or []}
        cited_ids = {selected[handle.split(":", 1)[0]] for handle in handles
                     if handle.split(":", 1)[0] in selected}
        source_ids = set()
        if targets:
            for row in receipts or []:
                if row.get("tool_name") == "fetch_evidence_receipt":
                    continue
                names = _receipt_drug_names(row, bodies.get(row.get("receipt_id"), {}))
                keys = {drug_key(name)[0] for name in names}
                if targets & {key for key in keys if key}:
                    source_ids.add(row["receipt_id"])
        read_ids = {rid for rid, body in bodies.items()
                    if body.get("parent_receipt_id") in source_ids
                    or rid in {bodies.get(cited_id, {}).get("parent_receipt_id")
                               for cited_id in cited_ids}}
        receipts = [row for row in receipts or []
                    if row.get("receipt_id") in source_ids | read_ids | cited_ids]

    rows = []
    for receipt in receipts:
        body = bodies.get(receipt.get("receipt_id"), {})
        row = {key: deepcopy(receipt[key]) for key in (
            "receipt_id", "tool_name", "scope_id", "attempt_ordinal",
        ) if key in receipt}
        row["receipt_handle"] = receipt_handle(receipt)
        row["discovery_only"] = True
        row["read_instruction"] = "Call fetch_evidence_receipt with this exact handle; cite only its returned evidence_handle."
        for key in ("status", "retrieval_status", "reason", "available_sections", "body_chars"):
            if key in body:
                row[key] = deepcopy(body[key])
        if receipt.get("tool_name") in {"pharmacy_label_lookup", "drug_label_lookup_skill"}:
            directory = envelope(receipt, {"evidence_handoff_version": "1.0.0"})
            row["section_handles"] = directory.get("section_handles", {})
            row["section_chars"] = directory.get("section_chars", {})
            if "attempts" in directory:
                row["attempts"] = directory["attempts"]
            if "attempts_omitted" in directory:
                row["attempts_omitted"] = directory["attempts_omitted"]
        identity = body.get("identity") or {}
        if isinstance(identity, dict):
            row["identity"] = {key: identity[key] for key in (
                "canonical_name", "route", "jurisdiction", "source_version",
            ) if key in identity}
        if receipt.get("tool_name") == "fetch_evidence_receipt":
            for key in ("parent_receipt_id", "source_selector", "source_kind",
                        "offset", "continuation_offset", "read_required", "source_is_excerpt"):
                if key in body:
                    row[key] = deepcopy(body[key])
        rows.append(row)
    return rows


def source_context(outputs, patient_input="", tasks=None, receipts=None):
    """Bind full upstream content/revisions; expose a task-scoped model projection."""
    upstream = sorted((r for r in outputs if r.get("agent") != PHARMACY_AGENT
                       and valid_clinical_output(r)), key=lambda r: r.get("agent", ""))
    rows = [{"agent": r.get("agent"), "output_id": r.get("output_id"),
             "revision": r.get("source_revision", 0), "status": r.get("status"),
             "output": r.get("output") or {}} for r in upstream]
    primary = next((r for r in rows if r["agent"] == "primary-oncology-specialist"), {})
    assessment = (primary.get("output") or {}).get("systemic_assessment") or {}
    raw_options = assessment.get("systemic_options") or [] if isinstance(assessment, dict) else []
    options = raw_options if isinstance(raw_options, list) else []
    source_option_errors = [] if isinstance(assessment, dict) and isinstance(raw_options, list) else [
        {"reason": "invalid_options_container"}]
    source_option_errors.extend(
        {"index": index, "reason": "invalid_option_container"}
        for index, option in enumerate(options) if not isinstance(option, dict))
    options = [option for option in options if isinstance(option, dict)]
    source_option_errors.extend(
        {"index": index, "reason": "missing_or_invalid_option_id"}
        for index, option in enumerate(options)
        if not isinstance(option.get("option_id"), str) or not option.get("option_id").strip()
    )
    option_ids = [option["option_id"] for option in options
                  if isinstance(option.get("option_id"), str) and option.get("option_id").strip()]
    source_option_errors.extend(
        {"option_id": option_id, "reason": "duplicate_option_id"}
        for option_id in sorted({option_id for option_id in option_ids if option_ids.count(option_id) > 1}))
    projected = {
        "source_context_sha256": digest({"clinical_outputs": rows, "patient_input": patient_input}),
        "source_option_ids": option_ids,
        "source_option_errors": source_option_errors,
        "projection_contract": {
            "version": "1.0.0",
            "scope": "pharmacy_decision_fields_citation_digests_and_receipt_directory",
            "full_source_hash_includes": "all upstream outputs, identities, revisions and raw patient input",
            "excluded_model_payloads": (
                "citation replay arguments/results/verification metadata; evidence_alignment "
                "duplicating source claim text; surgical citation tool payloads"
            ),
            "evidence_access": (
                "The available_evidence_receipts directory is task-scoped discovery metadata, "
                "not the complete evidence pool or clinical support. Use list_run_receipts for "
                "other actual sources and fetch_evidence_receipt for full text. Never invent "
                "missing options or handles."
            ),
            "long_string_encoding": (
                "A string whose JSON encoding exceeds 1000 chars is represented as _source_context_long_string; "
                "concatenate chunks in order to recover the exact original string."
            ),
        },
        "latest_clinical_outputs": [_project_clinical_output(row) for row in rows],
    }
    if receipts is not None:
        projected["available_evidence_receipts"] = pharmacy_receipt_index(receipts, tasks, outputs=outputs)
    return projected


def source_context_json(context):
    def encoded(text):
        return (json.dumps(text, ensure_ascii=False)[1:-1]
                .replace("\u0085", "\\u0085")
                .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))

    def chunks(text):
        current = ""
        encoded_chars = 0
        for character in text:
            size = len(encoded(character))
            if current and encoded_chars + size > 1000:
                yield current
                current = ""
                encoded_chars = 0
            current += character
            encoded_chars += size
        if current:
            yield current

    def line_bounded(value):
        if isinstance(value, str) and len(encoded(value)) > 1000:
            return {
                "_source_context_long_string": {
                    "encoding": "concatenate_chunks_in_order",
                    "original_chars": len(value),
                    "chunks": list(chunks(value)),
                },
            }
        if isinstance(value, list):
            return [line_bounded(item) for item in value]
        if isinstance(value, dict):
            return {key: line_bounded(item) for key, item in value.items()}
        return value

    rendered = json.dumps(line_bounded(context), ensure_ascii=False, indent=2)
    return (rendered.replace("\u0085", "\\u0085")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def fact_candidates(patient):
    """Exact source mentions only; units and dates require clinical interpretation."""
    patterns = {"neutrophils": r"\b(?:NEUT|ANC)\b[^\n，。；;]{0,55}",
                "platelets": r"\b(?:PLT|platelets)\b[^\n，。；;]{0,55}"}
    rows = []
    for parameter, pattern in patterns.items():
        for m in re.finditer(pattern, patient, re.I):
            text = m.group()
            rows.append({"candidate_id": "pf_" + digest([parameter, m.start(), text])[:16],
                         "parameter": parameter, "source_quote": text,
                         "start": m.start(), "end": m.end(),
                         "explicit_absolute_unit": bool(re.search(r"/\s*[lL]\b", text)) and "%" not in text})
    return rows


def _normalize_patient_whitespace(text):
    return re.sub(r"\s+", " ", text).strip()


def _contains_patient_quote(quote, patient):
    normalized = _normalize_patient_whitespace(quote)
    return bool(normalized) and normalized in _normalize_patient_whitespace(patient)


def _drug_alias_quote_candidates(quote):
    from skills.molecular_evidence_tools.scripts.api_tools import drug_name_quote_alias_groups

    variants = [quote]
    for names in drug_name_quote_alias_groups():
        expanded = []
        for value in variants:
            present = [name for name in names if name in value]
            if not present:
                expanded.append(value)
                continue
            pattern = re.compile("|".join(
                re.escape(name) for name in sorted(present, key=len, reverse=True)))
            for replacement in names:
                candidate = pattern.sub(lambda _: replacement, value)
                if candidate not in expanded:
                    expanded.append(candidate)
        if len(expanded) > 64:
            return []
        variants = expanded
    return variants


def _matches_longer_protected_drug(candidate, patient):
    from skills.molecular_evidence_tools.scripts.api_tools import drug_name_quote_protected_terms

    candidate_key = re.sub(r"\s+", "", candidate).casefold()
    patient_key = re.sub(r"\s+", "", patient).casefold()
    if not candidate_key:
        return False

    def occurrences(text, needle):
        start = text.find(needle)
        while start >= 0:
            yield start, start + len(needle)
            start = text.find(needle, start + 1)

    candidate_spans = list(occurrences(patient_key, candidate_key))
    for term in drug_name_quote_protected_terms():
        term_key = re.sub(r"\s+", "", term).casefold()
        if not term_key:
            continue
        for term_start, term_end in occurrences(patient_key, term_key):
            for candidate_start, candidate_end in candidate_spans:
                overlaps = max(candidate_start, term_start) < min(candidate_end, term_end)
                covers_term = candidate_start <= term_start and candidate_end >= term_end
                if overlaps and not covers_term:
                    return True
    return False


def resolve_patient_record_quote(quote, patient):
    if not isinstance(quote, str) or not isinstance(patient, str):
        return None
    from core.specialist_output_hydration import (
        _is_informative_patient_quote, resolve_unique_patient_record_quote,
    )
    candidates = [quote]
    wrapped = re.fullmatch(
        r"\s*(?:原文|病历原文|引文)\s*[:：]\s*(?:“([^”]*)”|\"([^\"]*)\"|‘([^’]*)’|'([^']*)')[。．.]?\s*",
        quote, re.DOTALL)
    if wrapped:
        candidates.append(next(value for value in wrapped.groups() if value is not None))
    resolution_candidates = list(candidates)
    for candidate in candidates:
        resolution_candidates.extend(_drug_alias_quote_candidates(candidate))
    resolved_quotes = set()
    for candidate in dict.fromkeys(resolution_candidates):
        if not _is_informative_patient_quote({"source_core_summary": candidate}, candidate):
            continue
        if _matches_longer_protected_drug(candidate, patient):
            continue
        resolved = resolve_unique_patient_record_quote(candidate, patient)
        if resolved is not None:
            resolved_quotes.add(resolved)
            if len(resolved_quotes) > 1:
                return None
    return next(iter(resolved_quotes)) if resolved_quotes else None


def _is_patient_fact_candidate(claim):
    if not isinstance(claim, dict) or not (
            claim.get("evidence_level") == "N/A"
            and claim.get("claim_type") == "patient_observation"
            and not (claim.get("evidence_handle") or claim.get("evidence_receipt_id"))
            and claim.get("tool_name") in {None, "", "patient_record"}):
        return False
    from core.specialist_output_hydration import has_external_source_marker
    return (claim.get("citation_type") in {None, "", "patient_record"}
            and claim.get("verification_method") in {None, "", "patient_record"}
            and not has_external_source_marker(claim))


def canonicalize_pharmacy_fact_quotes(output, patient):
    canonicalized = deepcopy(output)
    assessment = canonicalized.get("pharmacy_assessment") or {}
    for facts in (assessment.get("fact_checks"), canonicalized.get("fact_checks")):
        for fact in facts or []:
            if not isinstance(fact, dict):
                continue
            resolved = resolve_patient_record_quote(fact.get("source_quote"), patient)
            if resolved is not None:
                fact["source_quote"] = resolved
    for claim in canonicalized.get("pharmacy_citations") or []:
        if not _is_patient_fact_candidate(claim):
            continue
        resolved = resolve_patient_record_quote(claim.get("source_core_summary"), patient)
        if resolved is not None:
            claim["source_core_summary"] = resolved
    return canonicalized


def finding(kind, owner, location, description, instruction, *, closure_policy="mechanical_absence"):
    return WorkflowReviewFinding(finding_id="wv_" + digest([kind, location, description])[:16],
                                 kind=kind, owner=owner, location=location,
                                 description=description, repair_instruction=instruction,
                                 closure_policy=closure_policy)


def _is_valid_patient_fact_quote(claim, patient):
    from core.specialist_output_hydration import _is_informative_patient_quote
    return (_is_informative_patient_quote(claim, patient)
            and resolve_patient_record_quote(claim.get("source_core_summary"), patient) is not None)


def _patient_record_quote_finding(claim, patient):
    claim_id = claim.get("claim_id") if isinstance(claim, dict) else None
    if (not isinstance(claim_id, str) or not claim_id.strip()
            or not _is_patient_fact_candidate(claim)):
        return None
    if _is_valid_patient_fact_quote(claim, patient):
        return None
    return finding(
        "patient_fact", PHARMACY_AGENT,
        "pharmacy_citations." + claim_id,
        "患者事实缺少有临床信息量的原始病历连续引句",
        "将source_core_summary复制为原始病历中可唯一定位的一段连续原句；仅允许Unicode空白差异，不要使用省略号、拼接、改写、纯标点或孤立单字；此类患者事实无需外部回执。")


def _unattempted_obligation_finding(task):
    status = task.get("status") if isinstance(task, dict) else getattr(task, "status", None)
    if status != "not_attempted":
        return None
    obligation_id = (task.get("obligation_id") if isinstance(task, dict)
                     else getattr(task, "obligation_id", None))
    if not isinstance(obligation_id, str) or not obligation_id.strip():
        return None
    return finding(
        "patient_fact", PHARMACY_AGENT, "evidence_obligations." + str(obligation_id),
        "已声明的药学取证任务尚未执行（真实状态披露；未执行的原因待该SA明确，不预断为表述错误或数据不可得）",
        "取得所需正文或复用已有合法回执；若本题不适用或被策略限制，明确其理由与真实状态。",
        closure_policy="clinical_review")


def _obligation_execution_findings(task, outputs, receipts, context, pharmacy_scope):
    from types import SimpleNamespace
    if isinstance(task, dict):
        task = SimpleNamespace(**task)
    receipt_ids = []
    if context.get("evidence_handoff_version"):
        from skills.evidence_reliability.scripts.handoff import resolve_handle
        for handle in task.receipt_ids:
            try:
                row, selector = resolve_handle(receipts, handle, context)
                receipt_ids.append(handle if selector else row["receipt_id"])
            except ValueError:
                receipt_ids.append(handle)
        task.receipt_ids = receipt_ids
    table = {row.get("receipt_id"): row for row in receipts}
    rows = [table.get(receipt_id) for receipt_id in task.receipt_ids]
    selected_parent_ids = {
        _execution_body(row).get("parent_receipt_id") for row in rows
        if isinstance(row, dict) and row.get("tool_name") == "fetch_evidence_receipt"
        and row.get("scope_id") == pharmacy_scope and validate_receipt(row, context)
    }

    def authorized_execution(row):
        if not validate_receipt(row, context):
            return False
        if row.get("scope_id") == pharmacy_scope:
            return True
        return (row.get("tool_name") != "fetch_evidence_receipt"
                and row.get("receipt_id") in selected_parent_ids)

    valid = bool(rows) and all(authorized_execution(row) for row in rows)
    identity_rows = [_execution_identity_row(row, table, context) for row in rows]
    coverage_identity_rows = [
        identity for row, identity in zip(rows, identity_rows)
        if authorized_execution(row) and authorized_execution(identity)
        and _execution_receipt_matches(task, identity, outputs)
    ]
    coverage_gaps = _execution_component_gaps(task, coverage_identity_rows, outputs)
    relevant = (valid and len(identity_rows) == len(rows) and all(
        authorized_execution(identity) and _execution_receipt_matches(task, identity, outputs)
        for identity in identity_rows)
        and not coverage_gaps
        and _execution_attempts_complete(identity_rows, receipts, context, pharmacy_scope))
    coverage_detail = ""
    coverage_action = ""
    if coverage_gaps:
        coverage_detail = "；确定性组件覆盖缺口：" + "、".join(coverage_gaps)
        if task.purpose == "interaction":
            if all(" × " in gap for gap in coverage_gaps):
                coverage_action = (" 对上述每个缺失组合分别调用 drug_interaction_skill(drug_a=组合中第一个药物, "
                                   "drug_b=组合中第二个药物)，读取真实返回并绑定对应回执；")
            else:
                coverage_action = (" 先补齐明确的结构化组件身份；对单组件标签缺口分别调用 "
                                   "pharmacy_label_lookup(drug_name=实际缺失药物或已选择的替代药物, "
                                   "expected_route=对应途径)，读取真实返回并绑定对应回执；")
    execution_bodies = [_execution_body(row) for row in identity_rows]
    partial_bodies = [_execution_body(row) for row in rows]
    findings = []
    if task.status == "blocked_by_policy" and context.get("evidence_policy", "standard") == "standard":
        blocked = relevant and all(
            body.get("status") == "blocked_by_policy" for body in execution_bodies)
        if not blocked:
            findings.append(finding("missing_evidence", PHARMACY_AGENT, "evidence_obligations." + task.obligation_id,
                                    "策略阻断声明没有相应策略或执行回执", "按真实返回标记未命中/失败/部分正文；不能把查询失败归因为策略禁止。"))
    if task.status == "attempted_failed":
        failed = (relevant and any(
            _execution_attempt_failed(row, body)
            for row, body in zip(identity_rows, execution_bodies)) and all(
            body.get("status") == "blocked_by_policy" or _execution_attempt_failed(row, body)
            for row, body in zip(identity_rows, execution_bodies)))
        if not failed:
            findings.append(finding("missing_evidence", PHARMACY_AGENT, "evidence_obligations." + task.obligation_id,
                                    "未成功取证状态未关联完整、相关且真实的无正文、失败或策略阻断回执" + coverage_detail,
                                    coverage_action + "链接当前药学专科实际执行的同药物/途径无正文、失败或策略阻断回执；不能用其他药物、其他工具或正文回执替代。"))
    if task.status == "partial_content":
        partial = relevant and any(
            execution_body_present(row, body) and (
                body.get("retrieval_status") in {"partial_content", "content_available"}
                or body.get("status") in {"success", "partial"})
            for row, body in zip(rows, partial_bodies))
        if not partial:
            findings.append(finding("missing_evidence", PHARMACY_AGENT, "evidence_obligations." + task.obligation_id,
                                    "部分正文状态未关联完整、相关且真实的执行回执" + coverage_detail,
                                    coverage_action + "链接当前药学专科实际执行的同药物/途径正文或读取回执；不得留空或借用其他执行记录。"))
    unattempted_finding = _unattempted_obligation_finding(task)
    if unattempted_finding is not None:
        findings.append(unattempted_finding)
    if task.status == "fulfilled" and not relevant:
        findings.append(finding("missing_evidence", PHARMACY_AGENT, "evidence_obligations." + task.obligation_id,
                                "自报取证完成但没有完整、相关且可验证的回执" + coverage_detail,
                                coverage_action + "按真实记录区分未查、失败、部分正文或策略限制。"))
    return findings, valid, rows


def pharmacy_candidate_findings(output, patient, *, upstream_outputs, source_options,
                                receipts, context, pharmacy_scope,
                                revision_tasks=None, prior_output=None):
    from core.pharmacy_output_hydration import hydrate_pharmacy_output
    try:
        candidate = canonicalize_pharmacy_fact_quotes(output, patient)
    except (AttributeError, KeyError, TypeError, ValueError):
        candidate = deepcopy(output)
    if revision_tasks is not None:
        from core.stable_pharmacy_revision import (
            _ASSESSMENT_FIELDS, _NEW_CLAIM, _UPSERT_IDENTITIES,
            _evidence_references, revision_scope,
        )
        scope = revision_scope(revision_tasks, prior_output)
        assessment = candidate.get("pharmacy_assessment") or {}
        scoped_assessment = {
            "medication_reconciliation": deepcopy(
                assessment.get("medication_reconciliation") or []),
            "evidence_obligations": [],
        }
        for field in _ASSESSMENT_FIELDS:
            if field not in scope or field not in assessment:
                continue
            value = deepcopy(assessment[field])
            field_scope = scope[field]
            identity_key = _UPSERT_IDENTITIES.get(field)
            if field_scope != "*" and isinstance(value, list) and identity_key:
                value = [row for row in value if isinstance(row, dict)
                         and row.get(identity_key) in field_scope]
            scoped_assessment[field] = value
        linked_claim_ids = _evidence_references(scoped_assessment)
        prior_claims = (prior_output or {}).get("pharmacy_citations") or []
        prior_claim_ids = {
            row.get("claim_id") for row in prior_claims if isinstance(row, dict)
        } if isinstance(prior_claims, list) else set()
        claims = candidate.get("pharmacy_citations")
        claims = claims if isinstance(claims, list) else []
        claim_scope = scope.get("pharmacy_citations")
        selected = claim_scope if isinstance(claim_scope, set) else set()
        claims = [row for row in claims if isinstance(row, dict) and (
            (row.get("claim_id") in prior_claim_ids
             and (claim_scope == "*" or row.get("claim_id") in selected))
            or (row.get("claim_id") not in prior_claim_ids
                and row.get("claim_id") in linked_claim_ids
                and (claim_scope == "*" or _NEW_CLAIM in selected)))]
        candidate = {
            "pharmacy_assessment": scoped_assessment,
            "pharmacy_citations": deepcopy(claims),
        }
    findings = []
    claims = candidate.get("pharmacy_citations")
    for claim in claims if isinstance(claims, list) else []:
        row = _patient_record_quote_finding(claim, patient)
        if row is not None:
            findings.append(row)
    obligations = (candidate.get("pharmacy_assessment") or {}).get("evidence_obligations")
    for obligation in obligations if isinstance(obligations, list) else []:
        single = {
            "pharmacy_assessment": {
                "medication_reconciliation": deepcopy(
                    (candidate.get("pharmacy_assessment") or {}).get(
                        "medication_reconciliation") or []),
                "evidence_obligations": [deepcopy(obligation)],
            },
            "pharmacy_citations": [],
        }
        try:
            hydrated = hydrate_pharmacy_output(
                single, upstream_outputs=upstream_outputs, source_options=source_options,
                receipts=receipts, context=context, pharmacy_scope=pharmacy_scope,
                require_complete_matrix=False, validate_contract=False)
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        for task in (hydrated.get("pharmacy_assessment") or {}).get("evidence_obligations") or []:
            rows, _, _ = _obligation_execution_findings(
                task, upstream_outputs, receipts, context, pharmacy_scope)
            if task.get("status") == "fulfilled" and rows:
                task = {**task, "status": "partial_content"}
                rows, _, _ = _obligation_execution_findings(
                    task, upstream_outputs, receipts, context, pharmacy_scope)
            findings.extend(rows)
    return [row.model_dump() for row in findings]


def _upstream_claim_index(outputs):
    index = {}
    for row in outputs:
        if row.get("agent") == PHARMACY_AGENT or not valid_clinical_output(row):
            continue
        for _, claims in iter_specialist_claim_collections(row.get("output") or {}):
            for claim in claims:
                if isinstance(claim, dict) and claim.get("claim_id"):
                    index.setdefault(claim["claim_id"], []).append(
                        (row.get("agent"), row.get("output_id")))
    return index


def _has_explicit_citation_marker(statement, claim_id):
    statement = re.sub(r"\s+", " ", statement.replace("’", "'").replace("‘", "'"))
    pattern = re.compile(
        rf"(?P<marker>\bsee\s+|见\s*){re.escape(claim_id)}(?![\w-])", re.IGNORECASE)
    for match in pattern.finditer(statement):
        start = match.start("marker")
        clause_start = 1 + max(statement.rfind(delimiter, 0, start)
                               for delimiter in (".", "!", "?", ";", "；", "。", "\n"))
        prefix = statement[clause_start:start]
        if prefix.rstrip().endswith("意"):
            continue
        if re.search(r"\b(?:not|never|cannot|can't|don't|doesn't|didn't|couldn't|shouldn't|wouldn't|isn't|aren't|unable\s+to|fails?\s+to|failed\s+to|without)\b[^.!?;；。\n]{0,30}$",
                     prefix, re.IGNORECASE):
            continue
        if re.search(r"(?:未|没有|无法|不能|并非|不曾)[^。；;.!?\n]{0,30}$|(?:不|无)\s*$", prefix):
            continue
        return True
    return False


def _with_declared_upstream_rule_links(output, outputs):
    upstream = _upstream_claim_index(outputs)
    linked = deepcopy(output)
    assessment = linked.get("pharmacy_assessment") or {}
    conditions = assessment.get("eligibility_and_safety") or [] if isinstance(assessment, dict) else []
    for condition in conditions if isinstance(conditions, list) else []:
        if not isinstance(condition, dict):
            continue
        statement = "\n".join(condition.get(key) or "" for key in (
            "rule_statement", "prerequisite_action", "toxicity_adjustment_or_support"))
        declared = [claim_id for claim_id, owners in sorted(upstream.items())
                    if len(owners) == 1 and _has_explicit_citation_marker(statement, claim_id)]
        if declared:
            condition["rule_evidence_ids"] = list(dict.fromkeys([
                *(condition.get("rule_evidence_ids") or []), *declared]))
    return linked


def _has_non_drug_hold_monitoring_label(task):
    option_ids = getattr(task, "option_ids", None) or []
    label = re.sub(r"\s+", "", getattr(task, "drug_or_regimen", "")).casefold()
    legacy_labels = {f"暂缓系统治疗（{option_id}）执行阈值" for option_id in option_ids}
    legacy_labels |= {f"暂缓系统治疗({option_id})执行阈值" for option_id in option_ids}
    return label == "non_drug_hold_monitoring" or label in legacy_labels


def _hold_has_non_drug_placeholder(selected):
    from skills.evidence_reliability.scripts.identity import drug_key, route_key
    unknown_routes = {"", "unknown", "未知", "不详", "未明确", "未记录", "n/a", "none"}
    administration_fields = (
        "dose_value", "dose_basis", "dose_unit", "administration_days",
    )
    for option in selected:
        has_placeholder = False
        for component in option.get("components") or []:
            if not isinstance(component, dict) or not component.get("drug_name"):
                return False
            if component.get("component_kind", "drug") != "non_drug_placeholder":
                continue
            if (component.get("status") != "held"
                    or route_key(component.get("route")) not in unknown_routes
                    or any(component.get(field) for field in administration_fields)
                    or drug_key(component["drug_name"])[1]):
                return False
            has_placeholder = True
        if not has_placeholder:
            return False
    return True


def _is_non_drug_hold_monitoring(task, outputs):
    option_ids = getattr(task, "option_ids", None) or []
    if (getattr(task, "purpose", None) != "monitoring" or not option_ids
            or any(getattr(task, name, None) for name in (
                "canonical_drug", "expected_route", "jurisdiction"))
            or getattr(task, "regimen_components", None)
            or getattr(task, "required_sections", None)
            or not _has_non_drug_hold_monitoring_label(task)):
        return False
    primary = next((row for row in outputs
                    if row.get("agent") == "primary-oncology-specialist"
                    and valid_clinical_output(row)), {})
    options = ((primary.get("output") or {}).get("systemic_assessment") or {}).get("systemic_options") or []
    selected = [option for option in options if isinstance(option, dict)
                and option.get("option_id") in option_ids]
    return (len(selected) == len(set(option_ids))
            and all(option.get("action") in {"hold", "contingent"} for option in selected)
            and _hold_has_non_drug_placeholder(selected))


def _target_names(value):
    targets = []
    for part in re.split(r"\s*(?:\bor\b|或|\+)\s*", str(value or ""), flags=re.IGNORECASE):
        target = re.sub(r"\s*[（(][^()（）]*[）)]", "", part).strip(" ,;，；()（）")
        if target:
            targets.append(target)
        for qualifier in re.findall(r"[（(]([^()（）]*)[）)]", part):
            for item in re.split(r"[,，;；]", qualifier):
                item = item.strip()
                if not re.match(r"^(?:如|例如|e\.g\.)\s*", item, flags=re.IGNORECASE):
                    continue
                item = re.sub(r"^(?:如|例如|e\.g\.)\s*", "", item, flags=re.IGNORECASE)
                item = re.sub(r"\s*(?:择一|可选|示例)$", "", item).strip()
                if item:
                    targets.append(item)
                    generic_code_alias = re.fullmatch(
                        r"([A-Za-z][A-Za-z0-9]*)/([A-Za-z]+-\d+)(?:类)?", item)
                    negated = re.search(
                        r"不采用|不使用|禁用|排除|避免|禁止|停用|不推荐|"
                        r"未(?:曾)?(?:使用|采用)|不再使用|不用|不应使用|不可使用", part)
                    if generic_code_alias and not negated:
                        from skills.evidence_reliability.scripts.identity import drug_key
                        aliases = generic_code_alias.groups()
                        identities = [drug_key(alias) for alias in aliases]
                        if (all(recognized for _, recognized in identities)
                                and identities[0][0] == identities[1][0]):
                            targets.extend(aliases)
    return list(dict.fromkeys(targets))


def _obligation_target_names(task):
    values = [*(task.regimen_components or []), task.canonical_drug, task.drug_or_regimen]
    return list(dict.fromkeys(name for value in values for name in _target_names(value)))


def _obligation_component_groups(task):
    from skills.evidence_reliability.scripts.identity import drug_key
    raw_components = task.regimen_components or [task.drug_or_regimen]
    components = [part.strip() for component in raw_components
                  for part in re.split(r"\s*\+\s*", str(component or "")) if part.strip()]
    total_parts = (re.split(r"\s*\+\s*", task.drug_or_regimen)
                   if task.regimen_components and len(components) == len(raw_components) else [])
    groups = []
    for index, component in enumerate(components):
        names = _target_names(component)
        if not task.regimen_components and len(components) == 1 and task.canonical_drug:
            names += _target_names(task.canonical_drug)
        if index < len(total_parts):
            aliases = _target_names(total_parts[index])
            if len(names) == 1 and len(aliases) == 1:
                component_key, component_known = drug_key(names[0])
                alias_key, alias_known = drug_key(aliases[0])
                if component_known and alias_known and component_key != alias_key:
                    names += aliases
                else:
                    names = aliases
            else:
                names += aliases
        keys = {drug_key(name)[0] for name in names} - {""}
        if keys:
            groups.append(keys)
    return groups


def _obligation_name_conflict(task):
    from skills.evidence_reliability.scripts.identity import drug_key

    def different_known_drugs(left, right):
        left_key, left_known = drug_key(left)
        right_key, right_known = drug_key(right)
        return left_known and right_known and left_key != right_key

    if task.regimen_components:
        total_parts = re.split(r"\s*\+\s*", task.drug_or_regimen)
        if len(total_parts) == len(task.regimen_components):
            for component, total in zip(task.regimen_components, total_parts):
                names = _target_names(component)
                aliases = _target_names(total)
                if (len(names) == 1 and len(aliases) == 1
                        and different_known_drugs(names[0], aliases[0])):
                    return True
    elif task.canonical_drug:
        names = _target_names(task.drug_or_regimen)
        aliases = _target_names(task.canonical_drug)
        if (len(names) == 1 and len(aliases) == 1
                and different_known_drugs(names[0], aliases[0])):
            return True
    return False


def _execution_identity_row(row, table, context):
    if not isinstance(row, dict):
        return None
    if row.get("tool_name") != "fetch_evidence_receipt":
        return row
    try:
        body = json.loads(row["result_json"])
        parent = table.get(body.get("parent_receipt_id"))
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    return parent if validate_receipt(parent, context) else None


def _execution_identity_matches(query_key, body, expected_route):
    from skills.evidence_reliability.scripts.identity import drug_key, route_key
    identity = body.get("identity") or {}
    if not isinstance(identity, dict):
        return False
    if not identity:
        return body.get("status") == "blocked_by_policy"

    def names(key):
        value = identity.get(key) or []
        return [value] if isinstance(value, str) else value

    active = names("active_ingredients")
    generic = names("generic_names")
    canonical = str(identity.get("canonical_name") or "").strip()
    if active and (len(active) != 1 or drug_key(active[0])[0] != query_key):
        return False
    if generic and (len(generic) != 1 or drug_key(generic[0])[0] != query_key):
        return False
    if not active and not generic and (not canonical or drug_key(canonical)[0] != query_key):
        return False
    if canonical and drug_key(canonical)[0] != query_key:
        return False
    product = re.sub(r"\s+", " ", str(identity.get("product") or "")).strip().casefold()
    product = re.sub(
        r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml|l)\s*/\s*\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml|l)\b",
        "", product)
    if re.search(r"[/+;]|\b(?:and|plus|with|combination|combo|not|no|without)\b|联合|不含|不是", product):
        return False
    if expected_route:
        routes = names("routes")
        if identity.get("route"):
            routes = [identity["route"], *routes]
        if routes and not any(route_key(route) == expected_route for route in routes):
            return False
        if not routes and body.get("status") not in {
                "error", "no_hits", "metadata_only", "blocked_by_policy"}:
            return False
    return True


def _execution_receipt_matches(task, row, outputs):
    if not isinstance(row, dict):
        return False
    if _is_non_drug_hold_monitoring(task, outputs):
        return row.get("tool_name") in {
            "search_evidence", "fetch_evidence_passage", "pubmed_search_skill",
            "pubmed_fetch_pmids_skill", "read_evidence_page", "view_evidence_page",
        }
    try:
        args = json.loads(row["tool_args_json"])
        body = json.loads(row["result_json"])
    except (ValueError, TypeError, KeyError):
        return False
    if not isinstance(args, dict) or not isinstance(body, dict):
        return False
    from skills.evidence_reliability.scripts.identity import drug_key, route_key
    target_keys = {drug_key(target)[0] for target in _obligation_target_names(task)} - {""}
    if row.get("tool_name") == "drug_interaction_skill":
        query_keys = {drug_key(args.get(key))[0] for key in ("drug_a", "drug_b")} - {""}
        if task.purpose != "interaction" or len(query_keys) != 2:
            return False
        if not task.regimen_components and task.canonical_drug:
            external_key = drug_key(task.canonical_drug)[0]
            primary = next((row for row in outputs
                            if row.get("agent") == "primary-oncology-specialist"
                            and valid_clinical_output(row)), {})
            options = ((primary.get("output") or {}).get("systemic_assessment") or {}).get(
                "systemic_options") or []
            selected_ids = set(task.option_ids or [])
            option_keys = {
                drug_key(component.get("drug_name"))[0]
                for option in options if option.get("option_id") in selected_ids
                for component in option.get("components") or []
                if isinstance(component, dict) and component.get("drug_name")
                and component.get("component_kind", "drug") == "drug"
            } - {""}
            return (external_key in query_keys and bool(query_keys & option_keys)
                    and query_keys <= {external_key} | option_keys)
        return query_keys <= target_keys
    if row.get("tool_name") not in {"drug_label_lookup_skill", "pharmacy_label_lookup"}:
        return False
    query_name = str(args.get("drug_name") or "").strip()
    if not query_name:
        return False
    expected_route = route_key(task.expected_route or "")
    if expected_route in {"unknown", "未知", "不详", "未明确", "未记录", "n/a", "none"}:
        expected_route = ""
    query_route = route_key(args.get("expected_route") or "")
    if expected_route and query_route and query_route != expected_route:
        return False
    query_key = drug_key(query_name)[0]
    if query_key not in target_keys:
        return False
    if task.jurisdiction:
        expected_jurisdiction = task.jurisdiction.casefold()
        query_jurisdiction = str(args.get("jurisdiction") or "US").casefold()
        source_jurisdiction = str((body.get("identity") or {}).get("jurisdiction") or "").casefold()
        if ((query_jurisdiction and query_jurisdiction != expected_jurisdiction)
                or (source_jurisdiction and source_jurisdiction != expected_jurisdiction)):
            return False
    return _execution_identity_matches(query_key, body, expected_route)


def _execution_body(row):
    try:
        body = json.loads(row["result_json"])
    except (ValueError, TypeError, KeyError):
        return {}
    return body if isinstance(body, dict) else {}


def _execution_attempt_failed(row, body):
    status = body.get("status")
    if status in {"error", "no_hits", "metadata_only"}:
        return True
    return status in {"success", "partial"} and not execution_body_present(row, body)


def _execution_component_gaps(task, identity_rows, outputs):
    if _is_non_drug_hold_monitoring(task, outputs):
        return []
    from skills.evidence_reliability.scripts.identity import drug_key
    groups = _obligation_component_groups(task)
    if not groups:
        return ["未确定取证目标组件"]
    rows = [row for row in identity_rows if isinstance(row, dict)]
    interaction_rows = [row for row in rows if row.get("tool_name") == "drug_interaction_skill"]
    label_rows = [row for row in rows
                  if row.get("tool_name") in {"drug_label_lookup_skill", "pharmacy_label_lookup"}]
    pairs = []
    for row in interaction_rows:
        args = _json_arguments(row)
        pairs.append({drug_key(args.get(key))[0] for key in ("drug_a", "drug_b")} - {""})
    if not task.regimen_components and task.canonical_drug and (interaction_rows or not label_rows):
        external_key = drug_key(task.canonical_drug)[0]
        primary = next((row for row in outputs
                        if row.get("agent") == "primary-oncology-specialist"
                        and valid_clinical_output(row)), {})
        options = ((primary.get("output") or {}).get("systemic_assessment") or {}).get(
            "systemic_options") or []
        selected_ids = set(task.option_ids or [])
        component_keys = {
            drug_key(component.get("drug_name"))[0]
            for option in options if option.get("option_id") in selected_ids
            for component in option.get("components") or []
            if isinstance(component, dict) and component.get("drug_name")
            and component.get("component_kind", "drug") == "drug"
        } - {""}
        if not external_key or not component_keys:
            return ["未确定方案外药物或所选方案药物组件"]
        return [
            f"{external_key} × {component_key}"
            for component_key in sorted(component_keys)
            if not any({external_key, component_key} <= pair for pair in pairs)
        ]
    if interaction_rows:
        missing = set()
        for index, left in enumerate(groups):
            for right in groups[index + 1:]:
                for a in left:
                    for b in right:
                        if a != b and not any({a, b} <= pair for pair in pairs):
                            missing.add((a, b) if a <= b else (b, a))
        return [f"{a} × {b}" for a, b in sorted(missing)]
    queried = set()
    for row in rows:
        if row.get("tool_name") in {"drug_label_lookup_skill", "pharmacy_label_lookup"}:
            key = drug_key(_json_arguments(row).get("drug_name"))[0]
            if key:
                queried.add(key)
    return [" / ".join(sorted(group)) for group in groups if not group & queried]


def _json_arguments(row):
    try:
        args = json.loads(row["tool_args_json"])
    except (ValueError, TypeError, KeyError):
        return {}
    return args if isinstance(args, dict) else {}


def _execution_signature(row):
    from skills.evidence_reliability.scripts.identity import SECTION_ALIASES, drug_key, route_key
    tool_name = row.get("tool_name")
    args = _json_arguments(row)
    if tool_name == "drug_interaction_skill":
        return (tool_name, tuple(sorted(
            drug_key(args.get(key))[0] for key in ("drug_a", "drug_b"))))
    if tool_name in {"drug_label_lookup_skill", "pharmacy_label_lookup"}:
        requested = args.get("required_sections") or []
        requested = requested.split(",") if isinstance(requested, str) else requested
        sections = tuple(sorted({
            SECTION_ALIASES.get(str(section).strip(), str(section).strip())
            for section in requested if str(section).strip()
        }))
        return ("pharmacy_label_lookup", drug_key(args.get("drug_name"))[0],
                route_key(args.get("expected_route")),
                str(args.get("jurisdiction") or "US").strip().casefold(), sections)
    return (tool_name, json.dumps(args, ensure_ascii=False, sort_keys=True))


def _execution_attempts_complete(identity_rows, receipts, context, pharmacy_scope):
    selected = {row.get("receipt_id") for row in identity_rows if isinstance(row, dict)}
    signatures = {_execution_signature(row) for row in identity_rows if isinstance(row, dict)}
    for row in receipts:
        if (not isinstance(row, dict) or row.get("receipt_id") in selected
                or row.get("tool_name") == "fetch_evidence_receipt"
                or row.get("scope_id") != pharmacy_scope or not validate_receipt(row, context)):
            continue
        if _execution_signature(row) in signatures:
            return False
    return True


def _source_component_route_status(outputs, task, target):
    from skills.evidence_reliability.scripts.identity import drug_key, route_key
    target_key = drug_key(target)[0]
    if not target_key:
        return 0, set(), sorted(set(task.option_ids))
    primary = next((row for row in outputs
                    if row.get("agent") == "primary-oncology-specialist"
                    and valid_clinical_output(row)), {})
    options = ((primary.get("output") or {}).get("systemic_assessment") or {}).get("systemic_options") or []
    selected = [option for option in options
                if isinstance(option, dict) and option.get("option_id") in task.option_ids]
    by_option = [(option, [component for component in option.get("components") or []
                           if isinstance(component, dict) and component.get("drug_name")
                           and drug_key(component["drug_name"])[0] == target_key])
                 for option in selected]
    components = [component for _, matches in by_option for component in matches]
    missing_option_ids = sorted(set(task.option_ids) - {
        option.get("option_id") for option, matches in by_option if matches})
    unknown = {"", "unknown", "未知", "不详", "未明确", "未记录", "n/a", "none"}
    routes = {route_key(component.get("route")) for component in components
              if route_key(component.get("route")) not in unknown}
    return len(components), routes, missing_option_ids


def matrix_gaps(outputs, matrix):
    """Compare explicit source identifiers only; no inference of drug equivalence."""
    primary = next((r for r in outputs if r.get('agent') == 'primary-oncology-specialist'
                    and valid_clinical_output(r)), {})
    options = ((primary.get('output') or {}).get('systemic_assessment') or {}).get('systemic_options', [])
    gaps = []
    for option in options:
        if not isinstance(option, dict) or not option.get("option_id"):
            continue
        rows = [r for r in matrix if option['option_id'] in r.get('option_ids', [])]
        if not rows:
            gaps.append(option['option_id'] + ': missing option row')
        covered = {name for r in rows for name in r.get('component_names', [])}
        for component in option.get('components', []):
            if component.get('drug_name') and component['drug_name'] not in covered:
                gaps.append(option['option_id'] + ': ' + component['drug_name'])
    return gaps


def validate_review(patient, outputs, receipts, context):
    expected = source_context(outputs, patient)
    record = next((r for r in outputs if r.get("agent") == PHARMACY_AGENT), {})
    findings = []
    if not valid_clinical_output(record):
        findings.append(finding("execution", PHARMACY_AGENT, "pharmacy_assessment",
                                "药学未返回成功的结构化审查：" + str(record.get("error_message") or record.get("error_type") or "missing"),
                                "返回当前上下游版本对应的完整药学结构输出；保留无法完成的具体原因。"))
        return WorkflowValidation(status="issues", findings=findings).model_dump()
    output = _with_declared_upstream_rule_links(record.get("output") or {}, outputs)
    try:
        from schemas.v6_expert_schemas import OncologyPharmacyOutput
        review = OncologyPharmacyOutput.model_validate(output).pharmacy_assessment
    except ValueError as exc:
        findings.append(finding("execution", PHARMACY_AGENT, "pharmacy_assessment", str(exc), "修复药学schema及引用关系。"))
        return WorkflowValidation(status="issues", findings=findings).model_dump()
    for error in expected["source_option_errors"]:
        findings.append(finding("execution", "primary-oncology-specialist",
                                "systemic_assessment.systemic_options", json.dumps(error, ensure_ascii=False),
                                "修复上游option_id缺失或重复后重新提交；不得由药学猜测或合并方案身份。"))
    if (review.source_context_sha256 != expected["source_context_sha256"]
            or record.get("review_context_sha256") != expected["source_context_sha256"]):
        findings.append(finding("stale_review", PHARMACY_AGENT, "source_context_sha256",
                                "药学审查对应的上游版本已变化", "读取最新全部临床输出后重新审查；不得复用旧版结论。",
                                closure_policy="clinical_review"))
    if set(r.source_option_id for r in review.option_reviews) != set(expected["source_option_ids"]):
        findings.append(finding("source_plan", PHARMACY_AGENT, "option_reviews",
                                "药学未逐一对应当前系统治疗option IDs", "覆盖当前全部option，明确条件、不适用或未完成，不新增源option。"))
    checked = {f.parameter for f in review.fact_checks}
    if FACT_PARAMETERS - checked:
        findings.append(finding("patient_fact", PHARMACY_AGENT, "fact_checks",
                                "未核对全部要求的事实类别：" + ",".join(sorted(FACT_PARAMETERS - checked)),
                                "逐项回读原始病历，区分缺失、旧值、冲突与未知。"))
    candidates = fact_candidates(patient)
    for check in review.fact_checks:
        has_quote = bool(_normalize_patient_whitespace(check.source_quote or ""))
        resolved_quote = resolve_patient_record_quote(check.source_quote, patient) if has_quote else None
        protected_fragment = has_quote and _matches_longer_protected_drug(check.source_quote, patient)
        uninformative_present_quote = (
            check.status == "present" and not protected_fragment
            and (not has_quote or _contains_patient_quote(check.source_quote, patient)))
        if has_quote and resolved_quote is None and not uninformative_present_quote:
            source_of_quote = "原始病历"
            for record_row in outputs:
                if not valid_clinical_output(record_row):
                    continue
                for name, values in record_row["output"].items():
                    if not name.endswith("_citations") or not isinstance(values, list):
                        continue
                    for claim_row in values:
                        if isinstance(claim_row, dict) and check.source_quote in (claim_row.get("claim") or ""):
                            source_of_quote = "其他专科(" + str(record_row.get("agent")) + ")输出"
                            break
            findings.append(finding("patient_fact", PHARMACY_AGENT, "fact_checks." + check.parameter,
                                    "所引患者原句不是可唯一定位的原始病历子串，或属于更长药名的内部片段（Unicode 空白已归一化；来源：" + source_of_quote + "）",
                                    "回读原始病历并复制可唯一定位的完整连续原句，不能引用其他SA的改写或长药名内部片段作为原始事实。"))
        elif uninformative_present_quote and resolved_quote is None:
            findings.append(finding("patient_fact", PHARMACY_AGENT, "fact_checks." + check.parameter,
                                    "已提供事实但缺少原始引句或引句没有临床信息量",
                                    "复制原始病历中可定位的连续原句及采样/记录日期；不要使用纯标点或孤立单字。"))
        if check.status == "missing" and any(c["parameter"] == check.parameter and c["explicit_absolute_unit"] for c in candidates):
            findings.append(finding("patient_fact", PHARMACY_AGENT, "fact_checks." + check.parameter,
                                    "原文存在带绝对单位候选，与完全缺失声明冲突", "核对原句、单位及日期；缺更新值应写needs_recent_value，不直接认定可给药。"))
    from core.evidence_policy import current_context
    handoff = current_context().get('evidence_handoff_version') or context.get('evidence_handoff_version')
    if handoff:
        from skills.evidence_reliability.scripts.handoff import resolve_handle
        for task in review.evidence_obligations:
            converted = []
            for handle in task.receipt_ids:
                try:
                    row, selector = resolve_handle(receipts, handle, context)
                    converted.append(handle if selector else row['receipt_id'])
                except ValueError:
                    converted.append(handle)
            task.receipt_ids = converted
        if review.option_reviews and not review.evidence_support_matrix:
            findings.append(finding('missing_evidence',PHARMACY_AGENT,'evidence_support_matrix',
                '未逐问题说明实施条件的来源支持程度','按方案填写支持矩阵；无法取得来源时明确uncertain和后续动作，不用首页或目录替代正文。'))
        elif review.evidence_support_matrix:
            gaps = matrix_gaps(outputs, [r.model_dump() for r in review.evidence_support_matrix])
            if gaps:
                findings.append(finding('missing_evidence',PHARMACY_AGENT,'evidence_support_matrix',
                    '支持矩阵未覆盖当前方案/组件：' + '; '.join(gaps),
                    '逐option及drug_name原值填写component_names；未取得来源仍填写uncertain/unsupported、限制和下一步。'))
    table = {r.get("receipt_id"): r for r in receipts}
    global_claims = {
        c.get("claim_id") for r in outputs if valid_clinical_output(r)
        for name, values in r["output"].items()
        if name.endswith("_citations") and isinstance(values, list)
        for c in values if isinstance(c, dict) and c.get("claim_id")}
    upstream_claims = _upstream_claim_index(outputs)
    global_claims.update(upstream_claims)
    ambiguous_claims = {claim_id for claim_id, owners in upstream_claims.items() if len(owners) != 1}
    for row in review.findings:
        if not set(row.evidence_ids).issubset(global_claims):
            findings.append(finding("citation_display", PHARMACY_AGENT, "findings." + row.finding_id,
                                    "药学问题引用了不存在的跨专科claim ID", "核对实际上游claim IDs，或用原句定位且不编造引用。"))
        elif set(row.evidence_ids) & ambiguous_claims:
            findings.append(finding("citation_display", PHARMACY_AGENT, "findings." + row.finding_id,
                                    "药学问题引用了跨专科重复、无法确定来源的claim ID",
                                    "使用当前上游唯一claim ID；有歧义时披露限制，不猜测来源。"))
    for claim in output.get("pharmacy_citations", []):
        rid = claim.get("evidence_receipt_id")
        patient_fact_candidate = _is_patient_fact_candidate(claim)
        patient_observation = (
            patient_fact_candidate and _is_valid_patient_fact_quote(claim, patient)
        )
        if not patient_observation and not validate_receipt(table.get(rid), context):
            patient_finding = _patient_record_quote_finding(claim, patient)
            if patient_finding is not None:
                findings.append(patient_finding)
            else:
                findings.append(finding("missing_evidence", PHARMACY_AGENT, "pharmacy_citations." + str(claim.get("claim_id")),
                                        "外部药学声明没有有效真实工具回执", "引用实际返回的receipt ID，或明确尚未取得依据，不自报verified。"))
    for condition in review.eligibility_and_safety:
        external = {claim_id for claim_id in condition.rule_evidence_ids
                    if not claim_id.startswith("ph_")}
        unknown = external - set(upstream_claims)
        ambiguous = set(condition.rule_evidence_ids) & ambiguous_claims
        problems = []
        if unknown:
            problems.append("药学规则引用了不存在的claim ID：" + ", ".join(sorted(unknown)))
        if ambiguous:
            problems.append("药学规则引用了跨专科重复、无法确定来源的claim ID：" + ", ".join(sorted(ambiguous)))
        if problems:
            findings.append(finding("missing_evidence", PHARMACY_AGENT, "eligibility_and_safety." + condition.condition_id,
                                    "；".join(problems),
                                    "只链接本输出ph_ claim或当前上游唯一且实际存在的claim ID；有歧义时披露限制，不猜测来源。"))
        rule_fields = (condition.rule_statement, condition.prerequisite_action,
                       condition.toxicity_adjustment_or_support)
        if any(str(value or "").strip() for value in rule_fields) and not condition.rule_evidence_ids:
            findings.append(finding("missing_evidence", PHARMACY_AGENT, "eligibility_and_safety." + condition.condition_id,
                                    "药学规则未关联来源claim", "链接本输出ph_ claim，或当前上游实际存在的claim ID；也可在rule_statement用“见 claim_id”明确标记上游引用。查不到时将来源限制移入fact_checks/findings/limitations，不在其他安全字段保留无来源规则。"))
    pharmacy_scope = str(record.get("output_id") or "").rsplit("/", 1)[0]
    for task in review.evidence_obligations:
        if _obligation_name_conflict(task):
            findings.append(finding("missing_evidence", PHARMACY_AGENT,
                                    "evidence_obligations." + task.obligation_id,
                                    "取证任务总名称与组件是不同已识别药物，身份冲突",
                                    "核对并统一总名称、canonical_drug与regimen_components；不能用总名称覆盖不同药物组件。"))
        execution_findings, valid, rows = _obligation_execution_findings(
            task, outputs, receipts, context, pharmacy_scope)
        findings.extend(execution_findings)
        if task.status in {"fulfilled", "partial_content"} and valid:
            # Identity reconciliation only: a drug-specific label receipt for
            # another drug cannot establish fulfilment. This does not decide
            # whether the right drug's text clinically supports the conclusion.
            label_tools = {"drug_label_lookup_skill", "pharmacy_label_lookup"}
            identity_rows = []
            for row in rows:
                body = json.loads(row['result_json'])
                if row['tool_name'] == 'fetch_evidence_receipt' and body.get('parent_receipt_id') in table:
                    identity_rows.append(table[body['parent_receipt_id']])
                else:
                    identity_rows.append(row)
            if (all(row['tool_name'] in label_tools for row in identity_rows)
                    and not _is_non_drug_hold_monitoring(task, outputs)):
                if handoff:
                    from skills.evidence_reliability.scripts.identity import reconcile_drug
                    targets = task.regimen_components or [task.canonical_drug or task.drug_or_regimen]
                    bodies = [json.loads(row['result_json']) for row in identity_rows]
                    from skills.evidence_reliability.scripts.identity import route_key
                    effective_routes = {}
                    for name in targets:
                        component_count, source_routes, missing_option_ids = _source_component_route_status(outputs, task, name)
                        expected_route = route_key(task.expected_route or '')
                        if expected_route in {"", "unknown", "未知", "不详", "未明确", "未记录", "n/a", "none"}:
                            expected_route = ''
                        if not component_count:
                            findings.append(finding('missing_evidence',PHARMACY_AGENT,'evidence_obligations.'+task.obligation_id,
                                '取证任务药物不属于所选上游方案组件，方案组件归属无法确认：'+name,'将任务链接到实际包含该组件的option_ids；不能用其他option或空组件方案绕过药品和途径核验。'))
                        elif missing_option_ids:
                            findings.append(finding('missing_evidence',PHARMACY_AGENT,'evidence_obligations.'+task.obligation_id,
                                '取证任务药物未覆盖全部所选option，方案组件归属无法确认：'+name+' '+','.join(missing_option_ids),'逐option核对组件归属；不能用另一个option中的同药稀释当前option的错误归属。'))
                        if len(source_routes) == 1:
                            source_route = next(iter(source_routes))
                            if expected_route and route_key(expected_route) != source_route:
                                findings.append(finding('missing_evidence',PHARMACY_AGENT,'evidence_obligations.'+task.obligation_id,
                                    '取证任务途径与上游方案不一致：'+name,'按上游组件实际route核对任务和标签，不通过省略或改写expected_route绕过途径核验。'))
                            expected_route = expected_route or source_route
                        elif len(source_routes) > 1:
                            findings.append(finding('missing_evidence',PHARMACY_AGENT,'evidence_obligations.'+task.obligation_id,
                                '上游同一方案组件存在多个途径，需人工确认：'+name,'先澄清上游组件途径；不能用单一标签覆盖相互冲突的给药途径。'))
                        effective_routes[name] = expected_route
                    if not all(any(reconcile_drug(name,body,effective_routes[name])['status']=='matched' for body in bodies) for name in targets):
                        findings.append(finding('missing_evidence',PHARMACY_AGENT,'evidence_obligations.'+task.obligation_id,
                            '药品/途径身份不匹配或需要人工确认','核对来源声明的活性成分、通用名与途径；身份仍未确认时将任务保持partial_content/attempted_failed并披露限制，不重复同一查询，不自报fulfilled。',
                            closure_policy=('clinical_review' if task.status == 'partial_content'
                                            else 'mechanical_absence')))
                    if task.jurisdiction and not all((body.get('identity') or {}).get('jurisdiction','').casefold()==task.jurisdiction.casefold() for body in bodies):
                        findings.append(finding('missing_evidence',PHARMACY_AGENT,'evidence_obligations.'+task.obligation_id,
                            '标签地区与取证任务不一致','读取所需地区已登记的适用标签；来源不可得时保持partial/attempted_failed。'))
                    if task.status == "fulfilled":
                        from skills.evidence_reliability.scripts.identity import SECTION_ALIASES
                        for target in targets:
                            matching = {r['receipt_id']:r for r in identity_rows if reconcile_drug(target,json.loads(r['result_json']),effective_routes[target])['status']=='matched'}
                            if not matching:
                                # The identity finding above already owns this defect.
                                # Do not cascade it into a second, misleading section-read task.
                                continue
                            requested = set(task.required_sections)
                            if not requested:
                                for parent in matching.values():
                                    requested_arg = json.loads(parent['tool_args_json']).get('required_sections') or ''
                                    requested.update(requested_arg.split(',') if isinstance(requested_arg,str) else requested_arg)
                            requested = {SECTION_ALIASES.get(x.strip(),x.strip()) for x in requested if x.strip()}
                            observed = set()
                            for read_row in rows:
                                read_body = json.loads(read_row['result_json'])
                                selector = read_body.get('source_selector','')
                                if read_row['tool_name']=='fetch_evidence_receipt' and read_body.get('parent_receipt_id') in matching and selector.startswith('section:'):
                                    observed.add(selector.split(':',1)[1])
                            if not requested or not requested.issubset(observed):
                                findings.append(finding('missing_evidence',PHARMACY_AGENT,'evidence_obligations.'+task.obligation_id,
                                    '所声明药物的必需标签章节未逐项回读：'+target,
                                    '按该组件和required_sections读取真实章节；部分正文可引用，但未满足的任务保持partial_content。'))
                else:
                    from skills.molecular_evidence_tools.scripts.api_tools import normalize_drug_name_skill
                    def drug_key(name):
                        canonical = json.loads(normalize_drug_name_skill(name))["canonical_drug_name"]
                        return re.sub(r"\s+", " ", canonical).strip().casefold()
                    targets = [json.loads(row["tool_args_json"]).get("drug_name", "") for row in rows]
                    if drug_key(task.drug_or_regimen) not in {drug_key(name) for name in targets if name}:
                        findings.append(finding("missing_evidence",PHARMACY_AGENT,"evidence_obligations."+task.obligation_id,
                            "标签回执与取证任务的药物不匹配或尚未对齐名称","关联正确药物的真实回执；联合协议/别名不能直接对应时由药学说明对应关系，不自报已完成。"))
            evidence_tools = {"search_evidence", "fetch_evidence_passage", "pubmed_search_skill", "pubmed_fetch_pmids_skill",
                              "drug_label_lookup_skill", "pharmacy_label_lookup", "drug_interaction_skill",
                              "perioperative_safety_skill", "cns_drug_db_skill", "fetch_evidence_receipt", "read_evidence_page", "view_evidence_page"}
            if not any(row["tool_name"] in evidence_tools for row in rows):
                findings.append(finding("missing_evidence", PHARMACY_AGENT, "evidence_obligations." + task.obligation_id,
                                        "仅有名称/目录元数据，没有证据正文回执", "读取本题适用的正文或协议；名称标准化不能替代安全取证。"))
            bodies = []
            for row in rows:
                try:
                    bodies.append(json.loads(row["result_json"]))
                except (ValueError, TypeError):
                    bodies.append({"status": "unstructured"})
            if task.status == "fulfilled" and not any(
                    isinstance(body, dict) and body.get("status") == "success"
                    and body.get("retrieval_status") not in {"partial_content", "metadata_only", "no_hits", "error"}
                    for body in bodies):
                findings.append(finding("missing_evidence", PHARMACY_AGENT, "evidence_obligations." + task.obligation_id,
                                        "完成声明与返回的失败/部分正文状态不符", "保留已有正文，对本题必需缺项定向补查或记录限制。"))
    return WorkflowValidation(status="issues" if findings else "clear", findings=findings).model_dump()


def current_review(outputs, patient_input=""):
    expected = source_context(outputs, patient_input)
    record = next((r for r in outputs if r.get("agent") == PHARMACY_AGENT), {})
    output = _with_declared_upstream_rule_links(record.get("output") or {}, outputs)
    assessment = output.get("pharmacy_assessment")
    if (not valid_clinical_output(record) or not isinstance(assessment, dict)
            or expected["source_option_errors"]
            or assessment.get("source_context_sha256") != expected["source_context_sha256"]
            or record.get("review_context_sha256") != expected["source_context_sha256"]):
        return None
    try:
        from schemas.v6_expert_schemas import OncologyPharmacyOutput
        assessment = OncologyPharmacyOutput.model_validate(output).pharmacy_assessment.model_dump()
    except ValueError:
        return None
    if {r["source_option_id"] for r in assessment["option_reviews"]} != set(expected["source_option_ids"]):
        return None
    upstream = _upstream_claim_index(outputs)
    for condition in assessment["eligibility_and_safety"]:
        for claim_id in condition["rule_evidence_ids"]:
            if not claim_id.startswith("ph_") and len(upstream.get(claim_id, [])) != 1:
                return None
    for finding_row in assessment["findings"]:
        for claim_id in finding_row["evidence_ids"]:
            if not claim_id.startswith("ph_") and len(upstream.get(claim_id, [])) != 1:
                return None
    review = deepcopy(assessment)
    review["source_sa_output_id"] = record.get("output_id")
    review["source_revision"] = record.get("source_revision", 0)
    return review
