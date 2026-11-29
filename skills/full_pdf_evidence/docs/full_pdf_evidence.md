# Full PDF evidence 1.0.0-rc.1

This release installs a shared complete doctor corpus. All seven relevant specialist roles can list, search, read or view the same registered sources; clinical responsibility stays in their own Skills. The pharmacy specialist reviews medication implementation, while the independent auditor judges support and applicability.

## Build and installation

The builder requires the local original/OCR inventory and an isolated, revision-pinned multilingual encoder. The local encoder requirements are recorded in encoder-requirements.txt; it is invoked as a child process so the main MDT environment does not import its Transformers dependencies. Runtime encoding is offline. Downloading public model weights does not upload PDFs.

From the repository root:

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m skills.full_pdf_evidence.scripts.build \
  --source workspace/references/doctor_brain_metastasis_20261007 \
  --output workspace/references/doctor_brain_metastasis_20261007/full_corpus/snapshot_1.0.0-rc.1 \
  --encoder-python workspace/.venvs/pdf_evidence/bin/python \
  --encoder-model workspace/models/multilingual-e5-small \
  --encoder-revision 614241f622f53c4eeff9890bdc4f31cfecc418b3 \
  --publish-profile
```

An existing immutable output directory is rejected. Use a new versioned directory for a rebuild. The pointer publishes only after all source pages, SQLite and dense vectors are built and hashed. The profile contains machine-local encoder paths and should be rebuilt on another host, not copied as though portable.

## Runtime and rollback

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python core/v9_orchestrator_graph.py \
  --file patient_input/Set-2_field_packets/case_CaseN_patient_example_input.txt \
  --pharmacy-review-v1 --evidence-profile doctor-full-v1
```

Default CLI auto selects the installed full profile; an explicit --evidence-manifest takes precedence. --evidence-profile legacy selects the prior default catalog. Old fixed 1.0.0 manifests remain readable. A different profile/source fingerprint requires a new thread; do not resume an old checkpoint against another snapshot.

## Physical and clinical boundaries

33/33 PDFs and 618/618 pages are registered. The snapshot contains 2793 tokenizer-bounded chunks, 33 existing OCR supplements and 129 automatically detected native tables, with zero table detector exceptions. These are extraction counts, not clinical certification or table recall. Cross-page table reconstruction and a clinician-approved treatment graph are not part of this release.

Native text and OCR supplements are visibly separated. Full-document line ranges, page markers, source hashes and native block/table bounding boxes permit physical replay. read_evidence_page gives a limited preview plus fetch continuation; view_evidence_page renders the actual PDF. Automatic table previews and vector similarity do not authorize a dose or recommendation.

The current Chat/DeepAgent integration hands a rendered page to the model as an explicitly marked evidence image attachment after its receipt-bearing ToolMessage. This compatibility path was necessary because a ToolMessage image alone produced incorrect transcription in real testing. The receipt stores source/page/render hashes without image bytes. Model-facing page data remain part of the selected model context; local indexing is not a promise that the remote LLM sees no evidence text.

Unknown or after-cutoff dates and source scope flags stay visible. An authentic source is not necessarily current or applicable. SA must read the original and disclose limits; the formatter adds no clinical judgment.

## Test Evidence

2026-10-19, tiantan_mac, PYTHONPATH=.

- Unit: `pytest skills/full_pdf_evidence/tests/unit -q` — 13 passed (after image handoff test).
- Integration: `pytest skills/full_pdf_evidence/tests/integration -q` — 3 passed, using the real installed 33-document/618-page snapshot, real SQLite/PDF files and local encoder.
- Full regression including new integration: 667 passed, 2 skipped in 17.28s. Skipped tests are the pre-existing opt-in live integrations; not used to claim new clinical validation.
- Real DeepAgent page smoke: gpt-6-luna-2026-09-22 correctly transcribed Guideline statement / LoE/GoR / Consensus and the actual journal header from ABC PDF physical page4. Source image reached model context; one receipt, no base64 in receipt. Clinical approval=false.
- Additional raw image diagnostic: both Luna and Sol read the same page correctly when explicitly attached as an image. Earlier failed ToolMessage-only attempts are preserved as diagnostic observations rather than hidden.

Execution logs/JUnit/metadata reside in workspace/traces/full_corpus_rag_20261019. The complete MDT Case16 run is recorded separately; passing these engineering tests is not a clinical quality pass.

Case16 real MDT: 811.3 seconds, process exit0; five specialist scopes actually queried three full documents. 45 merged receipts were valid; the report retained four full-library tool citations. Final Gate1 failed (EGR0.50, SCR0.75), Gate2/3 were not reached; status research_report_saved_with_unresolved_gates. Pharmacy label/receipt alignment and missing SA citation bindings remain unresolved. A pre-existing citation merge also restored source claims the chair tried to remove. These outcomes prevent a clinical-success claim for this release.
