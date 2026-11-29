# Problem: full_pdf_evidence
## Goal
Make every registered page of the doctor PDF collection discoverable and readable by all relevant MDT specialists with local hybrid retrieval and physical provenance.
## Anti-goals
Clinical guideline interpretation, certified dose extraction, a curated treatment graph, universal OCR correctness, internet retrieval and changes to clinical safety gates are separate features. Existing OCR is reused, never misrepresented as verified native text.
## Upstream
Immutable corpus_manifest.json, originals, OCR supplements, local encoder weights and controlled build parameters.
## Downstream
clinical_evidence_retrieval tools, specialist registry, citation replay and CLI evidence profile.
## Context Resolutions
Local source inventory: 33 PDF files, 618 physical pages, 33 existing OCR supplements. PyMuPDF 1.24.14 is available in tiantan_mac; encoder is isolated from that environment.
Official references: https://pymupdf.readthedocs.io/en/latest/page.html ; https://sbert.net/docs/package_reference/sentence_transformer/SentenceTransformer.html ; https://huggingface.co/intfloat/multilingual-e5-small ; https://docs.langchain.com/oss/python/langchain/tools .
