# V9 systemic-treatment evaluation baseline — 2026-10-20

This commit fixes the code baseline before a single run of the ten locally
provided chemotherapy-focused cases. Private inputs, source PDFs, credentials,
patient-level reports and execution traces remain outside Git.

- Default chair: `azure/gpt-6-sol`; specialist, pharmacy and auditor:
  `azure/gpt-6-luna`. Keep the existing Chat tool compatibility settings and VLM.
- Add structured systemic-treatment options and independent pharmacy review.
- Expose the registered full-PDF corpus with page/source provenance and bounded
  receipt reading; failed lookups do not become positive evidence.
- Preserve chair-authored claim/grade revisions while restoring physical
  provenance; keep stable claim IDs and separate report revision IDs.
- Track repair tasks and execution checks, preserve one ordinary source-repair
  pass for formal audit, and require explicit clinical closure.
- Add one bounded auditor repair for omitted or duplicate per-claim judgments.

Validation: 723 tests passed, one skipped on the local installation. This is
engineering evidence, not a claim that systemic-treatment advice has improved.

The ten-case analysis first compares the semantic quality of old and new
systemic-treatment reports: patient/regimen understanding, continue/hold/modify/
switch reasoning, actionable alternatives, and toxicity/reassessment coverage.
Engineering reliability is assessed second. The final review is limited to
three actionable priorities. Historical reports provide a practical comparison,
not a controlled attribution of gains to the model, corpus or harness alone.
