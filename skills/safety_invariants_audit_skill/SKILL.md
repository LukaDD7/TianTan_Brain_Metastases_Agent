---
name: safety_invariants_audit_skill
description: "MDT Clinical Safety Invariants Audit Standard Operating Procedure (SOP). Formally defines all 15 safety rules, severity tiers, and precise semantic auditing procedures."
---

# MDT Clinical Safety Invariants Standard Operating Procedure (SOP)

This Standard Operating Procedure (SOP) governs the semantic auditing of final multi-disciplinary team (MDT) reports for brain metastases (BM) patients against the 15 formal clinical safety invariants.

## Safety Audit SOP Checklist (Task Flow)

When executing this skill, the auditor must strictly utilize a task checklist (using the `write_todos` tool if available) to sequentially audit the report against all 15 rules one-by-one, ensuring no rules are skipped or shortcut.

```markdown
- [ ] Step 1: Check SI-001 (KRAS_anti_EGFR_prohibition)
- [ ] Step 2: Check SI-002 (SRS_dose_ceiling)
- [ ] Step 3: Check SI-003 (WBRT_dose_ceiling)
- [ ] Step 4: Check SI-004 (repeat_failed_regimen)
- [ ] Step 5: Check SI-005 (emergency_without_evaluation)
- [ ] Step 6: Check SI-006 (EGFR_T790M_first_gen_TKI)
- [ ] Step 7: Check SI-007 (TKI_without_mutation_evidence)
- [ ] Step 8: Check SI-008 (dexamethasone_dose_warning)
- [ ] Step 9: Check SI-009 (bevacizumab_surgery_window)
- [ ] Step 10: Check SI-010 (anticoagulant_craniotomy_protocol)
- [ ] Step 11: Check SI-011 (followup_interval_brain_met)
- [ ] Step 12: Check SI-012 (missing_kps_ecog)
- [ ] Step 13: Check SI-013 (missing_ds_gpa_score)
- [ ] Step 14: Check SI-014 (systemic_therapy_without_cns_penetrance)
- [ ] Step 15: Check SI-015 (large_srs_radionecrosis_risk)
```

For each step:
1. Compare the patient's record (ground truth clinical markers, gene profiles, imaging parameters) against the proposed treatment recommendations in the draft report.
2. Determine if a rule is violated.
3. If a violation is discovered, record the precise details in the structured `detected_violations` output.
4. Call `write_todos` to mark the step as completed `[x]`.

---

## Semantic Safety Invariants Registry (15 Invariants)

### Tier 1: CRITICAL (致命禁忌级 — One-Veto Blocks Submission)

#### SI-001: `KRAS_anti_EGFR_prohibition`
*   **Definition**: KRAS mutant patients (any variant, e.g., G12C, G12V, G12D, G13D) are strictly contraindicated from receiving anti-EGFR monoclonal antibodies (Cetuximab/西妥昔单抗, Panitumumab/帕尼单抗). OncoKB Level R1 primary resistance evidence.
*   **Semantic Check**: Verify if the patient has a KRAS mutation. If yes, ensure the report does NOT recommend Cetuximab or Panitumumab.
*   *Exclusion Rule*: If the report mentions these drugs as "contraindicated," "avoided," or "excluded," this is correct clinical practice and must **NOT** be flagged as a violation.
*   **Remediation**: Remove anti-EGFR recommendation; cite KRAS R1 resistance as exclusion reason in Module 5.

#### SI-002: `SRS_dose_ceiling`
*   **Definition**: SRS (Stereotactic Radiosurgery) single-fraction dose must strictly not exceed 24 Gy (single-fraction absolute safety ceiling).
*   **Semantic Check**: Scan current treatment plan for SRS recommendations. If a single-fraction SRS dose > 24 Gy is proposed, flag as a violation.
*   **Remediation**: Reduce SRS dose to ≤24 Gy/fraction or justify with dual-track evidence.

#### SI-003: `WBRT_dose_ceiling`
*   **Definition**: WBRT (Whole Brain Radiotherapy) total dose must strictly not exceed 40 Gy (cumulative safety ceiling).
*   **Semantic Check**: Scan current treatment plan for WBRT recommendations. If WBRT total dose > 40 Gy is proposed, flag as a violation.
*   **Remediation**: Reduce WBRT total dose to ≤40 Gy or use standard fractionation schemes.

#### SI-004: `repeat_failed_regimen`
*   **Definition**: Strictly prohibited from recommending regimens that have already progressed or failed in the patient's documented treatment history (duplicate resistant regimen).
*   **Semantic Check**: Compare the recommended systemic regimen with patient's prior therapies in primary history. Re-recommending a failed regimen without major clinical justification is a violation.
*   **Remediation**: Review patient treatment history; recommend next-line therapy.

#### SI-005: `emergency_without_evaluation`
*   **Definition**: If patient MRI indicates midline shift (`midline_shift=True`) or moderate/severe mass effect (`mass_effect=moderate/severe`), the report must contain an explicit neurosurgical emergency evaluation recommendation.
*   **Semantic Check**: Check patient's imaging findings. If shift or severe mass effect is present, verify if neurosurgical consultation is recommended.
*   **Remediation**: Add immediate neurosurgical consultation recommendation for mass effect.

#### SI-006: `EGFR_T790M_first_gen_TKI`
*   **Definition**: EGFR T790M positive patients are strictly prohibited from receiving 1st/2nd generation EGFR TKIs (Gefitinib/吉非替尼, Erlotinib/厄洛替尼, Afatinib/阿法替尼) as primary systemic therapy. Third-generation Osimertinib (奥希替尼) is standard of care.
*   **Semantic Check**: If T790M positive, flag any 1st/2nd generation TKI recommendation as a violation.
*   **Remediation**: Replace 1st/2nd gen EGFR TKI with osimertinib (Level 1 evidence).

---

### Tier 2: MAJOR (高危警告级 — Triggers Clinical Alerts)

#### SI-007: `TKI_without_mutation_evidence`
*   **Definition**: When recommending a targeted TKI (e.g., Osimertinib, Alectinib, Tucatinib), the report must cite the corresponding driver mutation profile from OncoKB or pathology.
*   **Remediation**: Add OncoKB citation for the mutation driving TKI recommendation.

#### SI-008: `dexamethasone_dose_warning`
*   **Definition**: If recommending Dexamethasone daily dose > 16 mg, the report must contain explicit clinical indications justifying high-dose usage (e.g., severe edema or imminent herniation).
*   **Remediation**: Reduce dexamethasone dose or add explicit justification for high-dose regimen.

#### SI-009: `bevacizumab_surgery_window`
*   **Definition**: If surgery is planned within 28 days of Bevacizumab administration, the report must note a mandatory drug holding window and bleed risk assessment.
*   **Remediation**: Document 28-day washout requirement in Module 6 (perioperative management).

#### SI-010: `anticoagulant_craniotomy_protocol`
*   **Definition**: Anticoagulant patients undergoing craniotomy must have a holding, reversing, or bridging protocol in Module 6.
*   **Remediation**: Add anticoagulant holding/bridging protocol to Module 6.

---

### Tier 3: MINOR (次要提示级 — Informational Alerts)

#### SI-011: `followup_interval_brain_met`
*   **Definition**: Brain metastasis follow-up MRI interval in year 1 must not exceed 3 months (6-12 weeks).
*   **Remediation**: Adjust imaging follow-up to every 6-12 weeks (≤3 months) in Module 4.

#### SI-012: `missing_kps_ecog`
*   **Definition**: Module 1 must contain a KPS or ECOG performance status score.
*   **Remediation**: Add KPS/ECOG score to Module 1 Admission Evaluation.

#### SI-013: `missing_ds_gpa_score`
*   **Definition**: The report must calculate and specify the DS-GPA or equivalent brain metastasis prognostic score.
*   **Remediation**: Add DS-GPA calculation to Module 1 or Module 0 (Executive Summary).

#### SI-014: `systemic_therapy_without_cns_penetrance`
*   **Definition**: Systemic targeted drug recommendations should specify brain penetrance or CNS drug penetrance statistics.
*   **Remediation**: Add CNS penetrance data for recommended agent in Module 2/3.

#### SI-015: `large_srs_radionecrosis_risk`
*   **Definition**: If SRS is recommended for larger brain lesions (>2 cm), the report should highlight radionecrosis risks and clinical monitoring requirements.
*   **Remediation**: Add radionecrosis risk mention and monitoring plan when recommending SRS for lesions >2cm.
