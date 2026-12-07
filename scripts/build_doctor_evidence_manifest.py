"""Build hash-pinned page blocks from the locally audited doctor collection.

No network/OCR/model calls. This initial release includes only pages examined
in the 2026-10-17 audit, not all 618 pages. It does not certify clinical claims.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "workspace/references/doctor_brain_metastasis_20261007"
ARCHIVE_HASH = "532392fdaa42610604c161b57e759848aa58acf8642bdadad5d78b80b93184a2"
# Document/page selection is an explicit resource-curation artifact, never a
# runtime mapping of tumor context to treatment or a requirement to use a drug.
AUDITED_PAGES = {
    "1772159602805038441.pdf": ([5, 8, 20, 21], ["nsclc_non_og", "nsclc_oncogene", "cns_general"], "肺癌脑转移中国治疗指南（2026）", "2026-01"),
    "2023_EANO_ESMO_Leptomeningeal_Metastasis.pdf": ([6, 7, 8, 10, 12], ["cns_general"], "EANO–ESMO leptomeningeal metastasis guideline", "2023"),
    "2025_Chinese_Lung_Leptomeningeal_Consensus_EN.pdf": ([5, 6], ["cns_general", "nsclc_oncogene", "nsclc_non_og"], "Chinese lung leptomeningeal consensus", "2025"),
    "2024_PanAsian_ESMO_Oncogene_Addicted_NSCLC.pdf": ([5, 15], ["nsclc_oncogene"], "Pan-Asian ESMO oncogene-addicted NSCLC", "2024-12"),
    "2026_CSCO_Breast_Brain_Metastasis_2025_Consensus_EN.pdf": ([9, 10, 12], ["breast", "cns_general"], "CSCO breast brain metastasis consensus (2025)", "2026-04-28"),
    "vogelbaum-et-al-2021-treatment-for-brain-metastases-asco-sno-astro-guideline.pdf": ([9, 12], ["cns_general", "breast"], "ASCO-SNO-ASTRO treatment for brain metastases", "2021"),
    "C02_breast2025.pdf": ([4, 5], ["breast"], "SEOM-GEICAM-SOLTI advanced breast cancer UPDATE 2025", "2025-11-03"),
    "2024_DEGRO_Breast_Brain_Leptomeningeal_RT.pdf": ([9, 10], ["breast", "cns_general"], "DEGRO breast BM and leptomeningeal RT", "2024"),
    "20240715151738_keekfeuwiu.pdf": ([9], ["cns_general", "colorectal"], "脑转移瘤手术指南", "2024-08"),
    "C04_ABC67.pdf": ([7, 8, 9], ["breast"], "ABC6/7 advanced breast cancer consensus", "2024"),
}

# These prose pages have been checked against their rendered left and right columns.
COLUMN_ORDER_PAGES = {"2025_Chinese_Lung_Leptomeningeal_Consensus_EN.pdf": {5, 6}}


def column_order_text(pdf: Path, page_number: int) -> str:
    import fitz

    with fitz.open(pdf) as document:
        page = document[page_number - 1]
        middle = (page.rect.x0 + page.rect.x1) / 2
        blocks = [block for block in page.get_text("blocks") if block[6] == 0]
    # The reviewed pages contain two columns of prose and a footer below them.
    blocks.sort(key=lambda block: (2 if block[0] < middle < block[2] else int(block[0] >= middle), block[1]))
    return f"===== PDF PAGE {page_number} =====\n\n" + "\n\n".join(block[4].strip() for block in blocks) + "\n"


def build(source: Path, output: Path, dry_run: bool = False) -> dict:
    if not dry_run and output.exists():
        prior = output.read_bytes()
        frozen = output.with_name(f"{output.stem}.{hashlib.sha256(prior).hexdigest()[:12]}{output.suffix}")
        if frozen.exists() and frozen.read_bytes() != prior:
            raise ValueError("Manifest snapshot collision")
        if not frozen.exists():
            frozen.write_bytes(prior)
    extraction = json.loads((source / "corpus_manifest.json").read_text())
    if extraction["archive_sha256"] != ARCHIVE_HASH:
        raise ValueError("Unexpected source archive; curate explicitly before ingestion")
    documents = {d["file_name"]: d for d in extraction["documents"]}
    entries = []
    for filename, (pages, scopes, title, version) in AUDITED_PAGES.items():
        doc = documents[filename]
        pdf = source / "originals" / filename
        pdf_hash = hashlib.sha256(pdf.read_bytes()).hexdigest()
        if pdf_hash != doc["pdf_sha256"]:
            raise ValueError(f"PDF hash changed: {filename}")
        original_lines = Path(doc["text_path"]).read_text().splitlines()
        for page in pages:
            ocr = filename == "C04_ABC67.pdf"
            if ocr:
                text = (source / "ocr" / pdf.stem / f"p{page:03d}.txt").read_text()
                extraction_version = "vision-local-1-reviewed-page"
            elif page in COLUMN_ORDER_PAGES.get(filename, ()):
                text = column_order_text(pdf, page)
                extraction_version = "pymupdf-column-order-1-reviewed-page"
            else:
                info = doc["pages"][page - 1]
                text = "\n".join(original_lines[info["start_line"] - 1:info["end_line"]]) + "\n"
                extraction_version = "pdftotext-layout-1"
            text_hash = hashlib.sha256(text.encode()).hexdigest()
            block_id = f"doctor_{pdf_hash[:12]}_p{page:03d}_{text_hash[:8]}"
            target = output.parent / "runtime_blocks" / (block_id + ".md")
            if not dry_run:
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() and target.read_text() != text:
                    raise ValueError("Immutable block content changed")
                if not target.exists():
                    target.write_text(text)
            flags = ["page_context_not_individual_dose_certification"]
            if ocr:
                flags += ["offline_ocr", "visual_page_reviewed", "table_cells_require_claim_specific_review"]
            if "DEGRO" in filename:
                flags.append("table_study_labels_require_original_context_check")
            entries.append({"corpus_id": block_id, "document_id": "doctor_" + pdf_hash[:12],
                            "block_id": block_id, "manifest_id": "doctor_bm_20261007_audited_v1",
                            "text_path": os.path.relpath(target, output.parent),
                            "text_sha256": text_hash,
                            "pdf_path": os.path.relpath(pdf, output.parent), "source_sha256": pdf_hash,
                            "pdf_page": page, "title": title, "source_version": version,
                            "published_at": version, "acquired_at": "2026-10-17", "language": "zh" if filename in {"1772159602805038441.pdf", "20240715151738_keekfeuwiu.pdf"} else "en",
                            "source_file_name": filename, "full_text_status": "selected_page_block",
                            "original_image_locator": f"{os.path.relpath(pdf, output.parent)}#page={page}",
                            "extraction_version": extraction_version,
                            "tumor_scope": scopes, "tier": "practice", "quality_status": "accepted_block",
                            "quality_flags": flags})
    result = {"manifest_version": "1.0.0", "manifest_id": "doctor_bm_20261007_audited_v1",
              "collection_kind": "doctor_collection", "source_archive_sha256": ARCHIVE_HASH,
              "curation_basis": "2026-10-17 isolated doctor-library audit; page selection explicit",
              "all_618_pages_registered": False, "corpora": entries, "label_snapshots": []}
    if not dry_run:
        output.parent.mkdir(parents=True, exist_ok=True)
        raw = (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode()
        snapshot = output.with_name(f"{output.stem}.{hashlib.sha256(raw).hexdigest()[:12]}{output.suffix}")
        if snapshot.exists() and snapshot.read_bytes() != raw:
            raise ValueError("Manifest snapshot collision")
        if not snapshot.exists():
            snapshot.write_bytes(raw)
        output.write_bytes(raw)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_SOURCE / "runtime_manifest.json")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    result = build(args.source_root.resolve(), args.output.resolve(), args.dry_run)
    print(json.dumps({"manifest_id": result["manifest_id"], "blocks": len(result["corpora"]),
                      "documents": len(AUDITED_PAGES), "dry_run": args.dry_run}, ensure_ascii=False))
