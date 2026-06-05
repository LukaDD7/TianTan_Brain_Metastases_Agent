from pathlib import Path

import pandas as pd

from tools.patient_data_processor.scripts.build_source_packets import build_packets, read_long_table


def test_read_long_table_ignores_excel_tail_columns(tmp_path: Path):
    source = tmp_path / "cases.xlsx"
    df = pd.DataFrame(
        {
            "id": ["Case1"],
            "Visit": [1],
            "Feature": ["住院号"],
            "Value": ["DEMO_PATIENT_001"],
            "Unnamed: 4": ["formatted tail column"],
        }
    )
    df.to_excel(source, index=False)

    loaded = read_long_table(source)

    assert list(loaded.columns) == ["id", "Visit", "Feature", "Value"]
    assert loaded.iloc[0]["Value"] == "DEMO_PATIENT_001"


def test_build_packets_treats_duplicate_patient_ids_as_independent_cases(tmp_path: Path):
    source = tmp_path / "cases.xlsx"
    rows = [
        {"id": "Case1", "Visit": 1, "Feature": "住院号", "Value": "DEMO_PATIENT_003"},
        {"id": "Case1", "Visit": 1, "Feature": "现病史", "Value": "第一次来源文本。"},
        {"id": "Case2", "Visit": 1, "Feature": "住院号", "Value": "DEMO_PATIENT_003"},
        {"id": "Case2", "Visit": 1, "Feature": "现病史", "Value": "第二次来源文本。"},
    ]
    pd.DataFrame(rows).to_excel(source, index=False)

    summaries = build_packets(source, tmp_path / "out", dataset_name="unit")

    assert [item.source_case_id for item in summaries] == ["Case1", "Case2"]
    assert [item.patient_id for item in summaries] == ["DEMO_PATIENT_003", "DEMO_PATIENT_003"]
    assert (tmp_path / "out" / "case_Case1_patient_demo_003_input.txt").exists()
    assert (tmp_path / "out" / "case_Case2_patient_demo_003_input.txt").exists()
    first = (tmp_path / "out" / "case_Case1_patient_demo_003_input.txt").read_text(encoding="utf-8")
    second = (tmp_path / "out" / "case_Case2_patient_demo_003_input.txt").read_text(encoding="utf-8")
    assert "case_mode: independent_single_visit" in first
    assert "_V2" not in first + second


def test_decision_outcome_fields_are_fully_hidden_from_agent_packet(tmp_path: Path):
    source = tmp_path / "cases.xlsx"
    rows = [
        {"id": "Case1", "Visit": 1, "Feature": "住院号", "Value": "DEMO_PATIENT_006"},
        {"id": "Case1", "Visit": 1, "Feature": "现病史", "Value": "病史文本。"},
        {"id": "Case1", "Visit": 1, "Feature": "诊疗经过", "Value": "出院后治疗方案标签。"},
        {"id": "Case1", "Visit": 1, "Feature": "病理诊断", "Value": "术后病理标签。"},
    ]
    pd.DataFrame(rows).to_excel(source, index=False)

    summaries = build_packets(source, tmp_path / "out", dataset_name="unit")

    packet = (tmp_path / "out" / "case_Case1_patient_demo_006_input.txt").read_text(encoding="utf-8")
    assert summaries[0].excluded_decision_outcome_field_count == 2
    assert "诊疗经过" not in packet
    assert "病理诊断" not in packet
    assert "出院后治疗方案标签" not in packet
    assert "术后病理标签" not in packet


def test_brain_mri_size_pattern_is_only_quality_note(tmp_path: Path):
    source = tmp_path / "cases.xlsx"
    rows = [
        {"id": "Case1", "Visit": 1, "Feature": "住院号", "Value": "DEMO_PATIENT_006"},
        {"id": "Case1", "Visit": 1, "Feature": "头部MRI", "Value": "右额叶结节约22×19×16mm。"},
    ]
    pd.DataFrame(rows).to_excel(source, index=False)

    summaries = build_packets(source, tmp_path / "out", dataset_name="unit")

    packet = (tmp_path / "out" / "case_Case1_patient_demo_006_input.txt").read_text(encoding="utf-8")
    assert summaries[0].brain_mri_has_size_pattern is True
    assert "Input Quality Notes" not in packet
    assert "头部MRI字段内是否检测到尺寸样式" not in packet
