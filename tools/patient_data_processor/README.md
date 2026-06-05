# Patient Data Processor v3

Build field-preserving, leakage-controlled MDT input packets from long-table
Excel source data.

## Current Policy

This processor does not perform clinical feature extraction. It only converts
source `Feature -> Value` rows into Agent-readable Markdown packets while
preserving source wording.

Each Excel `id` is treated as one independent case. Repeated `住院号` values are
not merged and are not converted into `_V2/_V3` sequential visits.

## Leakage Fields

The generated Agent `.txt` inputs do not expose these fields as headings,
inventory items, or values:

- `入院诊断`
- `出院诊断`
- `诊疗经过`
- `出院时间`
- `病理诊断`

The manifest records only the number of removed decision/outcome fields per
case. It does not list those field names per case.

Pathology or molecular clues inside allowed free-text fields such as `现病史`
are preserved as raw source text. Specialist agents must interpret that text
themselves.

## Generate Current Evaluation Inputs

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

Output files:

- `case_{source_case_id}_patient_{patient_id}_input.txt`
- `source_packet_manifest.json`

## Verify

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q \
  tests/unit/patient_source_packet_builder_test.py
```

## Legacy Code

The older patient processor, cleaner, semantic reviewer, and demo_set_a generator
were archived under:

```text
archive/v8_legacy/tools/patient_data_processor/
```
