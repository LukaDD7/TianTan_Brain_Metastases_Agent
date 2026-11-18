"""Source identity, observed workflow checks, and scalar pharmacy label adapter."""
from __future__ import annotations

from copy import deepcopy
import json
import re

from core.clinical_output_admission import valid_clinical_output
from core.evidence_receipts import digest, validate_receipt
from skills.evidence_reliability.scripts.handoff import envelope, receipt_handle
from schemas.pharmacy import PharmacyAssessment, ReviewFinding, WorkflowValidation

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
    options = ((primary.get("output") or {}).get("systemic_assessment") or {}).get("systemic_options", [])
    projected = {
        "source_context_sha256": digest({"clinical_outputs": rows, "patient_input": patient_input}),
        "source_option_ids": [o["option_id"] for o in options],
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
        },
        "latest_clinical_outputs": [_project_clinical_output(row) for row in rows],
    }
    if receipts is not None:
        projected["available_evidence_receipts"] = pharmacy_receipt_index(receipts, tasks, outputs=outputs)
    return projected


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


def finding(kind, owner, location, description, instruction):
    return ReviewFinding(finding_id="wv_" + digest([kind, location, description])[:16],
                         kind=kind, owner=owner, location=location,
                         description=description, repair_instruction=instruction)


def matrix_gaps(outputs, matrix):
    """Compare explicit source identifiers only; no inference of drug equivalence."""
    primary = next((r for r in outputs if r.get('agent') == 'primary-oncology-specialist'
                    and valid_clinical_output(r)), {})
    options = ((primary.get('output') or {}).get('systemic_assessment') or {}).get('systemic_options', [])
    gaps = []
    for option in options:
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
    try:
        review = PharmacyAssessment.model_validate((record.get("output") or {}).get("pharmacy_assessment"))
    except ValueError as exc:
        findings.append(finding("execution", PHARMACY_AGENT, "pharmacy_assessment", str(exc), "修复药学schema及引用关系。"))
        return WorkflowValidation(status="issues", findings=findings).model_dump()
    if (review.source_context_sha256 != expected["source_context_sha256"]
            or record.get("review_context_sha256") != expected["source_context_sha256"]):
        findings.append(finding("stale_review", PHARMACY_AGENT, "source_context_sha256",
                                "药学审查对应的上游版本已变化", "读取最新全部临床输出后重新审查；不得复用旧版结论。"))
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
        if check.source_quote and check.source_quote not in patient:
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
                                    "所引患者原句不是原始病历子串（来源：" + source_of_quote + "）",
                                    "回读原始病历，不能引用其他SA的改写作为原始事实。"))
        if check.status == "present" and not check.source_quote:
            findings.append(finding("patient_fact", PHARMACY_AGENT, "fact_checks." + check.parameter,
                                    "已提供事实但缺少原始引句", "补入可定位原句及采样/记录日期。"))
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
                    converted.append(row['receipt_id'])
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
    output = record.get("output") or {}
    global_claims = {
        c.get("claim_id") for r in outputs if valid_clinical_output(r)
        for name, values in r["output"].items()
        if name.endswith("_citations") and isinstance(values, list)
        for c in values if isinstance(c, dict) and c.get("claim_id")}
    for row in review.findings:
        if not set(row.evidence_ids).issubset(global_claims):
            findings.append(finding("citation_display", PHARMACY_AGENT, "findings." + row.finding_id,
                                    "药学问题引用了不存在的跨专科claim ID", "核对实际上游claim IDs，或用原句定位且不编造引用。"))
    for claim in output.get("pharmacy_citations", []):
        rid = claim.get("evidence_receipt_id")
        patient_observation = claim.get("evidence_level") == "N/A" and not claim.get("tool_name")
        if not patient_observation and not validate_receipt(table.get(rid), context):
            findings.append(finding("missing_evidence", PHARMACY_AGENT, "pharmacy_citations." + str(claim.get("claim_id")),
                                    "外部药学声明没有有效真实工具回执", "引用实际返回的receipt ID，或明确尚未取得依据，不自报verified。"))
    for condition in review.eligibility_and_safety:
        if condition.rule_statement and not condition.rule_evidence_ids:
            findings.append(finding("missing_evidence", PHARMACY_AGENT, "eligibility_and_safety." + condition.condition_id,
                                    "药学规则未关联来源claim", "补查适用正文并链接ph_ claim；查不到则明确来源限制。"))
    for task in review.evidence_obligations:
        rows = [table.get(rid) for rid in task.receipt_ids]
        valid = bool(rows) and all(validate_receipt(row, context) for row in rows)
        if task.status == "blocked_by_policy" and context.get("evidence_policy", "standard") == "standard":
            blocked = False
            for row in rows:
                if validate_receipt(row, context):
                    try:
                        blocked |= json.loads(row["result_json"]).get("status") == "blocked_by_policy"
                    except (ValueError, TypeError, AttributeError):
                        pass
            if not blocked:
                findings.append(finding("missing_evidence", PHARMACY_AGENT, "evidence_obligations." + task.obligation_id,
                                        "策略阻断声明没有相应策略或执行回执", "按真实返回标记未命中/失败/部分正文；不能把查询失败归因为策略禁止。"))
        if task.status == "not_attempted":
            # True-state disclosure, not a wording defect: routing this as
            # patient_fact keeps the repair with pharmacy (the SA that owns the
            # obligation) instead of source_plan/missing_evidence's semantic
            # reassignment to the citation's source SA. The unexecuted
            # obligation may reflect data availability or scope limits that
            # are not a source-claim defect.
            findings.append(finding("patient_fact", PHARMACY_AGENT, "evidence_obligations." + task.obligation_id,
                                    "已声明的药学取证任务尚未执行（真实状态披露；未执行的原因待该SA明确，不预断为表述错误或数据不可得）",
                                    "取得所需正文或复用已有合法回执；若本题不适用或被策略限制，明确其理由与真实状态。"))
        if task.status == "fulfilled" and not valid:
            findings.append(finding("missing_evidence", PHARMACY_AGENT, "evidence_obligations." + task.obligation_id,
                                    "自报取证完成但没有可验证回执", "按真实记录区分未查、失败、部分正文或策略限制。"))
        if task.status == "fulfilled" and valid:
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
            if all(row['tool_name'] in label_tools for row in identity_rows):
                if handoff:
                    from skills.evidence_reliability.scripts.identity import reconcile_drug
                    targets = task.regimen_components or [task.canonical_drug or task.drug_or_regimen]
                    bodies = [json.loads(row['result_json']) for row in identity_rows]
                    if not all(any(reconcile_drug(name,body,task.expected_route or '')['status']=='matched' for body in bodies) for name in targets):
                        findings.append(finding('missing_evidence',PHARMACY_AGENT,'evidence_obligations.'+task.obligation_id,
                            '药品/途径身份不匹配或需要人工确认','使用规范成分、途径与逐组件来源对账；未知身份不能自动认可。'))
                    if task.jurisdiction and not all((body.get('identity') or {}).get('jurisdiction','').casefold()==task.jurisdiction.casefold() for body in bodies):
                        findings.append(finding('missing_evidence',PHARMACY_AGENT,'evidence_obligations.'+task.obligation_id,
                            '标签地区与取证任务不一致','读取所需地区已登记的适用标签；来源不可得时保持partial/attempted_failed。'))
                    from skills.evidence_reliability.scripts.identity import SECTION_ALIASES
                    for target in targets:
                        matching = {r['receipt_id']:r for r in identity_rows if reconcile_drug(target,json.loads(r['result_json']),task.expected_route or '')['status']=='matched'}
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
            if not any(isinstance(body, dict) and body.get("status") == "success"
                       and body.get("retrieval_status") not in {"partial_content", "metadata_only", "no_hits", "error"}
                       for body in bodies):
                findings.append(finding("missing_evidence", PHARMACY_AGENT, "evidence_obligations." + task.obligation_id,
                                        "完成声明与返回的失败/部分正文状态不符", "保留已有正文，对本题必需缺项定向补查或记录限制。"))
    return WorkflowValidation(status="issues" if findings else "clear", findings=findings).model_dump()


def current_review(outputs, patient_input=""):
    expected = source_context(outputs, patient_input)
    record = next((r for r in outputs if r.get("agent") == PHARMACY_AGENT), {})
    assessment = (record.get("output") or {}).get("pharmacy_assessment")
    if (not valid_clinical_output(record) or not isinstance(assessment, dict)
            or assessment.get("source_context_sha256") != expected["source_context_sha256"]
            or record.get("review_context_sha256") != expected["source_context_sha256"]):
        return None
    try:
        PharmacyAssessment.model_validate(assessment)
    except ValueError:
        return None
    if {r["source_option_id"] for r in assessment["option_reviews"]} != set(expected["source_option_ids"]):
        return None
    review = deepcopy(assessment)
    review["source_sa_output_id"] = record.get("output_id")
    review["source_revision"] = record.get("source_revision", 0)
    return review
