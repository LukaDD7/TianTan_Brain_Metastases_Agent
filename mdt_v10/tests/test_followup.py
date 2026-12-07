"""Source-window and one-revision regressions, with entirely synthetic content."""
import hashlib
import json
import re

from mdt_v10.retrieval import LocalGuidelines
from mdt_v10.fakes import FakeLLMProvider
from mdt_v10.models import ReviewerOutput
from .helpers import run_case
from .test_adversarial_regressions import material_review, LimitationOnlyRevisionProvider


def local_source(tmp_path, text, **metadata):
    path = tmp_path / "source.md"
    path.write_text(text)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"corpora": [{
        "corpus_id": "synthetic", "text_path": "source.md", "title": "Synthetic guideline",
        "tier": "practice", "text_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        **metadata,
    }]}))
    return LocalGuidelines(manifest)


def test_guideline_recommendation_and_qualifier_are_read_instead_of_reference_titles(tmp_path):
    text = (
        "# Recommendations\n\nRecommendation 1. Spectral target procedure is conditional.\n\n"
        "Qualifying statement: only when the prerequisite is confirmed.\n\n"
        "# References\n\n" + ("Spectral target procedure comparative trial bibliography.\n" * 30)
    )
    local = local_source(tmp_path, text)
    hits = local.search("spectral target procedure", timeout_seconds=1)
    assert hits
    candidate = local.read(hits[0], timeout_seconds=1)
    assert "Recommendation 1" in candidate.excerpt
    assert "only when the prerequisite is confirmed" in candidate.excerpt
    assert "bibliography" not in candidate.excerpt
    start, end = map(int, re.search(r";chars=(\d+):(\d+)", candidate.locator).groups())
    assert candidate.excerpt == text[start:end]


def test_matching_text_after_long_physical_line_is_not_lost_by_prefix_truncation(tmp_path):
    text = "# Source\n\n" + "Ordinary background sentence. " * 260 + "Quasar-target recommendation is here. " + "Other context. " * 100
    local = local_source(tmp_path, text)
    hit = local.search("quasar target", timeout_seconds=1)[0]
    candidate = local.read(hit, timeout_seconds=1)
    assert "Quasar-target recommendation is here." in candidate.excerpt
    start, end = map(int, re.search(r";chars=(\d+):(\d+)", candidate.locator).groups())
    assert start > 0
    assert candidate.excerpt == text[start:end]


def test_page_block_citation_retains_pdf_page_and_exact_text_window(tmp_path):
    text = "# Source\n\nSpectral procedure: conditional on a confirmed prerequisite.\n"
    local = local_source(tmp_path, text, pdf_page=6)
    hit = local.search("spectral procedure", timeout_seconds=1)[0]
    candidate = local.read(hit, timeout_seconds=1)
    assert candidate.locator.endswith(";pdf_page=6")
    assert candidate.excerpt == text[hit.start:hit.end]


def test_mixed_source_findings_get_one_revision_and_unresolved_re_review_stays_restricted(tmp_path):
    class Capture(LimitationOnlyRevisionProvider):
        def __init__(self):
            super().__init__()
            self.prior = None
        def complete(self, **kwargs):
            if kwargs["stage"] == "re_review":
                self.prior = json.loads(kwargs["prompt"].rsplit("\n\n输入：\n", 1)[1])["prior_material_findings"]
            return super().complete(**kwargs)
    findings = material_review().model_dump()["findings"]
    unsupported = {**findings[0], "target": "local_therapy", "repairable_with_current_sources": False,
                   "required_change": "Withdraw unsupported conclusion and retain the unanswered question"}
    findings.append(unsupported)
    provider = Capture()
    provider.queue("review", ReviewerOutput(findings=findings))
    provider.queue("re_review", ReviewerOutput(findings=[unsupported]))
    result = run_case(tmp_path, llm=provider)
    assert result.metadata.revision_attempted
    assert len(result.metadata.model_calls) == 5
    assert result.metadata.tool_calls == 1
    assert provider.prior == findings
    assert result.metadata.review_status == "unresolved_material_findings"
    assert result.report.actions == []


def test_invalid_reviewer_ids_do_not_enable_revision_or_publication(tmp_path):
    provider = FakeLLMProvider()
    review = material_review().model_dump()
    review["findings"][0]["supporting_ids"] = ["P9999"]
    provider.queue("review", ReviewerOutput.model_validate(review), ReviewerOutput.model_validate(review))
    result = run_case(tmp_path, llm=provider)
    assert not result.metadata.revision_attempted
    assert len(result.metadata.model_calls) == 4
    assert result.metadata.review_status == "review_unavailable"
    assert not result.report.decision_report_available


def test_explicit_corpus_selection_does_not_drift_to_a_different_source(tmp_path):
    local = local_source(tmp_path, "# Recommendation\n\nSpectral procedure: apply only to the stated population.\n")
    other = tmp_path / "other.md"
    other.write_text("# Recommendation\n\n" + "Spectral procedure unrelated population. " * 30)
    manifest = json.loads(local.manifest.read_text())
    manifest["corpora"].append({
        "corpus_id": "unrelated", "title": "Different population", "text_path": "other.md",
        "tier": "practice", "text_sha256": hashlib.sha256(other.read_bytes()).hexdigest(),
    })
    local.manifest.write_text(json.dumps(manifest))
    assert len(local.catalog(timeout_seconds=1)) == 2
    hits = local.search("spectral procedure", corpus_ids=["synthetic"], timeout_seconds=1)
    assert hits and all(hit.corpus_id == "synthetic" for hit in hits)
    import pytest
    with pytest.raises(ValueError, match="unknown requested"):
        local.search("spectral procedure", corpus_ids=["absent"], timeout_seconds=1)


def test_source_catalog_is_in_preparation_context_and_counts_as_one_operation(tmp_path):
    from mdt_v10.fakes import FakeEvidenceProvider
    class Source(FakeEvidenceProvider):
        def catalog(self, *, timeout_seconds):
            return [{"corpus_id": "synthetic", "title": "Synthetic guideline"}]
    class Capture(FakeLLMProvider):
        def complete(self, **kwargs):
            if kwargs["stage"] == "prepare":
                self.payload = json.loads(kwargs["prompt"].rsplit("\n\n输入：\n", 1)[1])
            return super().complete(**kwargs)
    provider = Capture()
    result = run_case(tmp_path, llm=provider, evidence=Source())
    assert result.exit_code == 0
    assert provider.payload["available_guidelines"][0]["corpus_id"] == "synthetic"
    assert result.metadata.tool_calls == 2
    assert result.metadata.tool_operations[0].operation == "local_guideline_catalog"


def test_long_paragraph_window_preserves_the_next_sentence_qualifier(tmp_path):
    qualifier = "However, this does not apply when the prerequisite is absent."
    text = "# Source\n\n" + "Background. " * 370 + "Quasar-target can be considered. " + qualifier + " More background. " * 300
    local = local_source(tmp_path, text)
    candidates = [local.read(hit, timeout_seconds=1) for hit in local.search("quasar target", timeout_seconds=1)]
    assert candidates
    for candidate in candidates:
        if "Quasar-target can be considered." in candidate.excerpt:
            assert qualifier in candidate.excerpt
            assert "paragraph_coverage=partial" in candidate.locator
            break
    else:
        raise AssertionError("matching recommendation missing")
