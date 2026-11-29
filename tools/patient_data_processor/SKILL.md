---
name: patient_data_processor
description: Build field-preserving, leakage-controlled MDT input packets from long-table Excel source data.
type: data_processing
version: 3.0.0
last_updated: 2026-06-02
---

# Patient Data Processor v3

This tool prepares evaluation inputs for the V9 MDT Agent. It is a source
packet builder, not a clinical feature extractor.

## Core Rule

Each Excel `id` is one independent case. Do not merge rows by `住院号`, do not
create `_V2/_V3`, and do not infer sequential visits.

## What The Tool Does

- Read only the long-table columns `A:D`: `id`, `Visit`, `Feature`, `Value`.
- Preserve allowed `Feature -> Value` pairs as Markdown sections.
- Keep raw source wording unchanged.
- Add only minimal source metadata to the Agent packet.
- Generate a `source_packet_manifest.json` for preprocessing audit.

## What The Tool Must Not Do

- Do not extract lesion count, maximum diameter, treatment line, progression
  state, diagnosis, or pathology interpretation.
- Do not rewrite clinical content.
- Do not expose decision/outcome fields to the Agent, including their field
  names.

## Decision/Outcome Fields Removed From Agent Input

The generated `.txt` files must not contain these fields as headings, inventory
items, or values:

- `入院诊断`
- `出院诊断`
- `诊疗经过`
- `出院时间`
- `病理诊断`

The manifest records only the count of excluded decision/outcome fields. It does
not list their names per case.

Pathology or molecular clues that appear inside allowed free-text fields such as
`现病史` are preserved as source text. Specialist agents must read and interpret
that text themselves.

## Recommended Commands

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python \
  tools/patient_data_processor/scripts/build_source_packets.py \
  --source /Users/lucachangretta/Desktop/TT_BM_test_10_case.xlsx \
  --output-dir patient_input/demo_set_a_field_packets \
  --dataset-name demo_set_a

PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python \
  tools/patient_data_processor/scripts/build_source_packets.py \
  --source examples/deidentified_demo_batch.tsv \
  --output-dir patient_input/demo_set_b_field_packets \
  --dataset-name demo_set_b
```

## Verification

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q \
  tests/unit/patient_source_packet_builder_test.py
```
