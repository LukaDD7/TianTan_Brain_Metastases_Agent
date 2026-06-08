# Set-1 Batch Review Notes

Date: 2026-06-08

Batch summary: `workspace/traces/batch_runs/20260608_095828/summary.json`

Scope: quality review record only. This note documents observed report-quality
issues and input-integrity checks from the completed Set-1 batch. It does not
define clinical truth and does not change runtime behavior.

## Batch Completion

- Set-1 completed 9/9 cases with `returncode=0`.
- Each case produced `report.json`, `report.html`, and `report.md`.
- Each case reached final safety-gate pass.

## Input Integrity Check

- For every Set-1 case, the LangGraph state `patient_input` matched the
  corresponding `patient_input/Set-1_field_packets/*.txt` file exactly after
  trimming outer whitespace.
- No file-mixing, missing field injection, or extra source-text injection was
  observed at the loader/state level.
- Final report identity metadata matched source input:
  - `patient_summary.patient_id` matched the source case identifier.
  - `patient_summary.patient_source_file` matched the field-packet path.
  - `patient_summary.patient_visit_label` remained `independent_case`.

## Rendering Check

- Doctor-facing `report.html` and compatibility `report.md` had no residual
  `[REF-X]` citation placeholders.
- No failed `DailyMed/openFDA label lookup error 404` text was rendered.
- No stale formatter-generated `放射性坏死风险评分` text was rendered.
- No adjacent duplicate citation markers were observed in the rendered HTML/MD.
- Some raw `report.json` text still retained adjacent duplicate citation labels
  in model-authored strings. The renderer currently cleans these for
  doctor-facing output, but JSON normalization may be considered later if raw
  JSON is used directly by downstream systems.

## Report Quality Issues To Track

### Case7 / `case_Case7_patient_612908_input.txt`

- Original chest CT included left upper-lobe multiple ground-glass nodules with
  short-term follow-up suggested.
- The final report safely treated systemic response as not clearly classifiable,
  but did not explicitly surface the ground-glass nodule follow-up detail.
- Quality risk: clinically relevant extracranial imaging context can be
  compressed away when it does not directly determine the brain-metastasis plan.

### Case9 / `case_Case9_patient_708387_input.txt`

- Original chest/abdomen imaging included COPD/emphysema/interstitial lung
  changes, pleural thickening, a small cardiophrenic lymph node, and benign-
  appearing liver/renal cyst findings.
- The final report captured the main lung cancer, MET alteration, and CNS
  decision context, but did not explicitly carry COPD/interstitial lung disease
  into the clinical risk background.
- Quality risk: pulmonary comorbidity may affect radiotherapy tolerance,
  systemic therapy risk discussion, and peri-treatment monitoring.

### Case10 / `case_Case10_patient_747724_input.txt`

- Original extracranial CT included breast postoperative state, improving
  chronic lung inflammation, thoracic/multiple bone changes where metastasis was
  not excluded, a smaller liver S7 lesion, and a stable adrenal nodule.
- The final report summarized HER2-positive breast cancer after multi-line
  therapy with relatively stable systemic disease, but did not explicitly list
  several extracranial disease-context details.
- Quality risk: stable/progressive systemic context can become too compressed
  when the report focuses on CNS control.

## Improvement Direction

- When field packets include extracranial CT, abdomen/pelvis CT, spine MRI, or
  other non-brain imaging fields, the final report should contain an explicit
  extracranial imaging summary covering:
  - measurable or suspicious metastatic disease;
  - relevant comorbid imaging findings that affect treatment risk;
  - whether systemic status is stable, progressive, responsive, or indeterminate;
  - important follow-up recommendations present in the source text.
- This should be enforced as a report-quality requirement for Orchestrator/SA
  synthesis rather than implemented inside the formatter. The formatter should
  continue to render only structured clinical content.
