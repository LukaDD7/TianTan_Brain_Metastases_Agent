# Doctor Review Package README

Date: 2026-06-08

Purpose: this package is for research and joint system-development review with
clinicians. It is not a production deployment output, not an automatically
validated clinical order, and not intended to replace MDT physician judgment.

## What Is Included

Recommended package contents:

- Doctor-readable HTML reports:
  - `workspace/traces/mdt_session_*/report.html`
- Runtime logs for audit/debug:
  - Set-1 logs: `workspace/traces/batch_runs/20260608_095828/*.log`
  - Set-2 logs: `workspace/traces/batch_runs/set2_full/*.log`
- Optional structured reports for internal review:
  - `workspace/traces/mdt_session_*/report.json`
  - `workspace/traces/mdt_session_*/report.md`

For clinician reading, `report.html` should be treated as the primary readable
artifact. Logs are mainly for the development team and can be used to understand
why the system revised or flagged a report.

## Review Status Categories

The current review package uses two practical status groups:

- `gates_passed`: the session reached `MDT SESSION COMPLETE: ALL SAFETY GATES PASSED`.
- `citation_audit_budget_exhausted_saved`: the system saved a readable report,
  but inline citation audit did not fully close before the retry/override budget
  was exhausted. These reports are still useful for research review, especially
  for judging whether the audit is too strict or whether the citation problem
  corresponds to a real clinical concern.

Important: `citation_audit_budget_exhausted_saved` does not automatically mean
the clinical recommendation is wrong. In several cases, the issue appears to be
that the audit did not recognize valid labels such as `Patient record`,
`local_cns_penetration_db`, or local review-corpus labels as acceptable inline
citations. Clinician feedback on whether these reports are still clinically
readable and useful is valuable.

## Set-1 Included Cases

Batch summary: `workspace/traces/batch_runs/20260608_095828/summary.json`

| Case | Patient ID | Session | Status | Primary HTML |
|---|---:|---|---|---|
| Case1 | 648772 | `mdt_session_861276d1` | `gates_passed` | `workspace/traces/mdt_session_861276d1/report.html` |
| Case2 | 640880 | `mdt_session_5a3cb064` | `gates_passed` | `workspace/traces/mdt_session_5a3cb064/report.html` |
| Case3 | 868183 | `mdt_session_f51a66d6` | `gates_passed` | `workspace/traces/mdt_session_f51a66d6/report.html` |
| Case4 | 665548 | `mdt_session_6f6b0d1b` | `citation_audit_budget_exhausted_saved` | `workspace/traces/mdt_session_6f6b0d1b/report.html` |
| Case6 | 638114 | `mdt_session_46c34ece` | `gates_passed` | `workspace/traces/mdt_session_46c34ece/report.html` |
| Case7 | 612908 | `mdt_session_2921203b` | `gates_passed` | `workspace/traces/mdt_session_2921203b/report.html` |
| Case8 | 605525 | `mdt_session_45b23abd` | `gates_passed` | `workspace/traces/mdt_session_45b23abd/report.html` |
| Case9 | 708387 | `mdt_session_e1009369` | `gates_passed` | `workspace/traces/mdt_session_e1009369/report.html` |
| Case10 | 747724 | `mdt_session_00e41538` | `gates_passed` | `workspace/traces/mdt_session_00e41538/report.html` |

Set-1 total: 9 saved reports; 8 gates-passed; 1 citation-audit budget-exhausted
but saved.

## Set-2 Included Cases

Batch summary: `workspace/traces/batch_runs/set2_full/summary.json`

The Set-2 run was manually interrupted during Case14. Cases 1-13 had already
completed and saved reports.

| Case | Patient ID | Session | Status | Primary HTML |
|---|---:|---|---|---|
| Case1 | 640880 | `mdt_session_40a4e744` | `citation_audit_budget_exhausted_saved` | `workspace/traces/mdt_session_40a4e744/report.html` |
| Case2 | 846891 | `mdt_session_5b3b49bf` | `gates_passed` | `workspace/traces/mdt_session_5b3b49bf/report.html` |
| Case3 | 855793 | `mdt_session_c71beadf` | `gates_passed` | `workspace/traces/mdt_session_c71beadf/report.html` |
| Case4 | 779411 | `mdt_session_a39ed0f0` | `citation_audit_budget_exhausted_saved` | `workspace/traces/mdt_session_a39ed0f0/report.html` |
| Case5 | 787777 | `mdt_session_d6bad5e3` | `citation_audit_budget_exhausted_saved` | `workspace/traces/mdt_session_d6bad5e3/report.html` |
| Case6 | 844105 | `mdt_session_3ee95e2d` | `citation_audit_budget_exhausted_saved` | `workspace/traces/mdt_session_3ee95e2d/report.html` |
| Case7 | 363291 | `mdt_session_cd35ed4b` | `gates_passed` | `workspace/traces/mdt_session_cd35ed4b/report.html` |
| Case8 | 638772 | `mdt_session_0eb2420c` | `citation_audit_budget_exhausted_saved` | `workspace/traces/mdt_session_0eb2420c/report.html` |
| Case9 | 877371 | `mdt_session_5309d188` | `gates_passed` | `workspace/traces/mdt_session_5309d188/report.html` |
| Case10 | 646846 | `mdt_session_25c06191` | `citation_audit_budget_exhausted_saved` | `workspace/traces/mdt_session_25c06191/report.html` |
| Case11 | 650180 | `mdt_session_d515b82c` | `citation_audit_budget_exhausted_saved` | `workspace/traces/mdt_session_d515b82c/report.html` |
| Case12 | 466104 | `mdt_session_54c5cccf` | `gates_passed` | `workspace/traces/mdt_session_54c5cccf/report.html` |
| Case13 | 466104 | `mdt_session_46e291d9` | `gates_passed` | `workspace/traces/mdt_session_46e291d9/report.html` |

Set-2 partial total: 13 saved reports; 6 gates-passed; 7 citation-audit
budget-exhausted but saved. Case14 was interrupted before report completion and
is not included as a completed report.

## Known Issues To Tell Reviewers

The current reports should be read as development outputs. Known issues include:

- Inline citation audit can be stricter than clinician readability requires.
  Some reports were marked budget-exhausted because the system did not recognize
  valid-looking inline labels such as `Patient record`, `review_breast_bcbm`, or
  `local_cns_penetration_db`.
- Some reports may contain repeated or verbose citation labels because the
  current HTML renderer prioritizes traceability over compact display.
- A small number of reports may contain unsupported template-like wording. One
  observed example is a radiation necrosis risk-score phrase that should be
  reviewed critically if present.
- Some reports intentionally state that key facts are unavailable, such as KPS,
  molecular status, exact brain lesion count, maximum diameter, systemic disease
  status, prior treatment line, or extracranial imaging response. These should
  not be treated as system failure when the source packet truly lacks the data.
- For cases with missing source fields, especially missing head MRI geometry or
  incomplete molecular results, the correct clinical behavior may be to propose
  conditional pathways rather than a single definitive plan.

## Suggested Clinician Feedback Questions

Please ask clinicians to focus on the following:

- Is the report clinically readable and useful for MDT discussion?
- Are patient facts copied correctly from the source information?
- Does the report clearly distinguish known facts from missing or uncertain data?
- Are the recommended treatment options reasonable, conditional, and safely
  framed?
- Are any drug recommendations, molecular interpretations, or radiation dose
  suggestions clinically inappropriate?
- Are citation problems mostly cosmetic/formatting issues, or do they reduce
  clinical trust?
- Should the system be allowed to show citation-audit budget-exhausted reports
  during research review, provided they are labeled as such?

## Development Follow-Up Already Identified

The development team is tracking these fixes:

- Make inline citation repair more deterministic and avoid full-report rewrites
  solely to fix citation formatting.
- Expand inline citation recognition to include patient-record and local corpus
  labels that are already represented in `claim_citations`.
- Add explicit summary status beyond `returncode`, such as `gates_passed`,
  `completed_with_warnings`, `citation_audit_budget_exhausted_saved`, and
  `incomplete`.
- Continue tightening report generation so unsupported scalar/template claims,
  such as uncited radiation-necrosis risk scores, do not enter the clinician
  report.
