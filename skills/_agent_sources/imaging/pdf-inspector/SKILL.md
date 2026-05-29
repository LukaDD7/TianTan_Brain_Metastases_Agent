---
name: pdf-inspector
description: "Deterministic PDF text extraction and visual verification tool for local guideline and imaging report PDFs. MUST be called when any parameter must come from a local PDF — prefer text extraction (Track 1), render pages (Track 2) when text is unclear, use VLM (Track 3) only after KG cache miss. Dual-track verification mandatory for all dose and safety-threshold values."
---

Extract content from PDFs; do not recall guideline values from training data when a source file exists.
Check cache before parsing. Check KG before calling VLM. Limit analyze_image to 3 calls per task.

Full protocol: `/skills/pdf-inspector/SKILL.md`
