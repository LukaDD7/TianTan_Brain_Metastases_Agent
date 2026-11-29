from skills.prognostic_scoring_skill.scripts.calculate_ds_gpa import calculate_ds_gpa_structured


def test_gi_case_uses_gi_gpa_not_lung_model():
    result = calculate_ds_gpa_structured(
        tumor_type_raw="胃/贲门腺癌",
        kps=60,
        age=57,
        n_brain_mets=2,
        has_ecm=True,
    )

    assert result["applicable"] is True
    assert result["can_calculate"] is True
    assert result["normalized_tumor_type"] == "GI"
    assert "GI-GPA" in result["score_system"]
    assert "Lung" not in result["score_system"]
    assert result["score"] <= result["max_score"]


def test_missing_required_factors_returns_no_numeric_score():
    result = calculate_ds_gpa_structured(
        tumor_type_raw="非小细胞肺癌",
        kps=80,
        age=58,
        n_brain_mets=None,
        has_ecm=None,
        molecular_positive=True,
    )

    assert result["applicable"] is True
    assert result["can_calculate"] is False
    assert result["score"] is None
    assert "n_brain_mets" in result["missing_factors"]
    assert "has_ecm" in result["missing_factors"]


def test_unsupported_primary_does_not_force_ds_gpa():
    result = calculate_ds_gpa_structured(tumor_type_raw="罕见肉瘤", kps=80)

    assert result["applicable"] is False
    assert result["can_calculate"] is False
    assert result["normalized_tumor_type"] is None
