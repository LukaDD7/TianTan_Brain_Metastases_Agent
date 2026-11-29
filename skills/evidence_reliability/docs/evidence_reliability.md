# Evidence reliability 1.0.0-rc.1

Engineering rc1.engineering.7.1 (core implementation7 plus ACI compatibility patch), 2026-10-19. The library fixes evidence transport and identity, not medical truth. CLI --pharmacy-review-v1 --evidence-reliability v1 activates handoff1.0.0, orchestration contract1.1.0-rc.1 and final payload3.1.0. Existing specialist source payload versions remain compatible. Since 2026-11-27 the CLI supports only --evidence-reliability v1; citation verification reads saved receipts and never reruns tools. Historical behavior requires the frozen source snapshot. Different source/context fingerprints require a new thread.

## Receipt handoff

Large labels return a bounded metadata envelope with the actual receipt alias, product identity, available section handles and character counts. Original bodies remain immutable execution rows. The Agent reads a section/hit through fetch_evidence_receipt and cites the resulting evidence_handle. It uses continuation_handle and continuation_offset to continue the source, rather than paging a new nested read result. Maximum text per read is 12000 characters. The agent-facing reader caches exact normalized windows and accepts new windows only at the disclosed continuation offset; the raw replay API remains compatible.

Aliases are exact hashes of full receipt IDs, validated against the current run/policy. A shortened original er_ ID is rejected. The alias does not authorize a source owned by another specialist when creating a new claim; an independent auditor can read run evidence. Binding copies the actual selected text and provenance, clears self-verified flags, and returns owner-addressed failures. Multi-hit receipts require a specific hit. A long truncated preview must be read before binding. Metadata/catalog/normalization/failure events are not positive clinical evidence.

Successful calls reuse their original receipt; failed calls have at most two identical attempts. The actual stored outcomes, including ordinal attempts, survive revision checkpoints. The generic guard is bypassed only for these controlled v1 executions; legacy still uses its prior guard.

## Citation and audit boundaries

The chair keeps a source evidence pool in state but only its actual used REF set populates the current report. The legacy all-positive-source merge is not applied in v1. An auditor appends new receipts under the current run/evidence-auditor scope. Per-claim IDs, support, applicability and physical observations feed deterministic arithmetic. Missing/duplicate audit IDs fail coverage; an empty evidence list cannot produce a perfect score.

Every saved v1 JSON receives a separate final_checks.json, containing its exact file hash, current draft/audited draft hashes, schema/physical binding checks, original full-report safety rules, structured-action rule projection, fact ledger and graph gates. The projection never erases a legacy safety failure. Gate2/3 not reached remain null; this final artifact does not change the graph outcome or constitute clinical approval.

## Identity and local label sources

The scalar pharmacy tool accepts jurisdiction. Known section aliases normalize deterministically; invalid names return allowed/invalid lists. Identity reconciliation separates recognized ingredient display aliases, explicit route suffixes and region/version metadata. Unknown names remain needs_identity_review; no arbitrary word stripping is allowed. Combo obligations reconcile declared components individually.

Explicit manifest label_snapshots can be read before network in v1. Each has canonical_name, relative path and sha256; body has source_version, route, jurisdiction, product and safety_sections. Paths must stay within the manifest directory and content hashes/cutoff/route/region are checked. This is an ingestion contract, not newly supplied Chinese label content. No absent label is fabricated. Drug-interaction failures return interaction_status=unknown and interaction_found=null.

## Test Evidence

2026-10-19, tiantan_mac, PYTHONPATH=.

- New library unit+real-artifact integration combined: **23 passed in1.88s**. Includes actual old Case16 successful >80000-character label, source hash/readback and the real33-document installed catalog.
- Final broad regression: **690 passed,2 skipped,5 PyMuPDF deprecation warnings in32.24s**. Skips are pre-existing opt-in live OncoKB/Azure tests. All23 new-library tests, including3 real-artifact integrations, are included.
- Negative cases: truncated/foreign/ambiguous handles, metadata-only labels, missing IDs, wrong drug/route, duplicate audit IDs, no-evidence score gaming, tampered local labels, unknown interaction status, removed citations and independent auditor scope/persistence.
- Two real MDT runs, Case16 and Case2, are recorded separately under workspace/traces/evidence_reliability_20261019. Their outcomes must be reported as observed; engineering tests do not imply clinician approval.

The source/Plan baseline is frozen under the same ignored trace directory. Exact delivery differences and version manifest reside in docs/v9/contracts/evidence_reliability_v1.

## Actual MDT and compatibility observations

Core engineering7: complete Case16 and Case2 runs used unchanged frozen41-file runtime fingerprints and the same33/618 corpus/model routes. Case16: EGR1.00/SCR1.00,9/9 physical citations, source pool20, support matrix5 rows, no shortened full IDs. Case2: EGR1.00/SCR0.50,10/10 physical citations, source pool20, support matrix still empty. Both retained unresolved graph gates2/3 and were stored as research reports; final JSON hashes match their final_checks attachments. Case16 also had a changed post-arbitration draft hash, correctly disclosed rather than reusing a prior audit as final approval.

The7.1 compatibility patch was validated with23 tests, broad690-test regression and a real gpt-6-luna-2026-09-22 DeepAgent receipt smoke:2 section reads, same parent source, exact original leading text,7.08 seconds. The two full MDT runs precede this small compatibility patch; no claim is made that a new complete MDT was rerun on7.1. Two earlier transcription diagnostics asked the model to count exactly40 characters and failed on character-count precision despite successful source reads; retained observations led to testing exact source snippets without assigning character arithmetic to the model.

Full run outcomes are not direct clinical-accuracy comparisons: active citation sets and strict per-claim support arithmetic changed. The core run's repeated log mentions of source errors are not unique-error counts. Genuine label availability, patient inputs, table interpretation, evidence-level grading and clinician approval remain distinct.
