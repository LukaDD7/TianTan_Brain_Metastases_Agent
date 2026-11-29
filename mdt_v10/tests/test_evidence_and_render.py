import ast
import hashlib
from pathlib import Path

from mdt_v10.evidence import EvidenceRegistry, retrieve_once
from mdt_v10.fakes import FakeEvidenceProvider
from mdt_v10.models import EvidenceCandidate, RetrievalQuery, RunConfig
from mdt_v10.pipeline import parse_source_spans
from mdt_v10.render import render_html, render_markdown

from .helpers import run_case


def test_source_spans_preserve_offsets_and_duplicate_text_locations():
    text = "same sentence\n\nsame sentence\n"
    spans = parse_source_spans(text)

    assert [item.id for item in spans] == ["P0001", "P0002"]
    for span in spans:
        assert text[span.start : span.end] == span.text
    assert spans[0].text == spans[1].text
    assert spans[0].start != spans[1].start


def test_registry_hashes_actual_excerpt_and_deduplicates_source():
    registry = EvidenceRegistry()
    candidate = EvidenceCandidate(
        source_type="paper",
        title="Synthetic",
        locator="PMID:SYNTHETIC",
        excerpt="actually retrieved synthetic passage",
    )

    first = registry.register(candidate)
    second = registry.register(candidate)

    assert first.id == second.id == "E0001"
    assert first.content_sha256 == hashlib.sha256(candidate.excerpt.encode()).hexdigest()
    assert registry.duplicated_sources == 1


def test_retrieval_deduplicates_queries_and_limits_calls():
    provider = FakeEvidenceProvider()
    query = RetrievalQuery(
        query="Synthetic   Query",
        intent="test",
        source_types=["guideline"],
    )
    duplicate = query.model_copy(update={"query": " synthetic query "})

    result = retrieve_once([query, duplicate], provider, RunConfig())

    assert result.tool_calls == 1
    assert result.deduplicated_queries == 1
    assert len(result.evidence) == 1


def test_renderer_escapes_html_and_uses_only_registered_sources(tmp_path):
    result = run_case(tmp_path)
    assert result.report is not None
    report = result.report.model_copy(update={"title": "<script>alert('x')</script>"})

    html = render_html(report)
    markdown = render_markdown(report)

    assert "<script>alert" not in html
    assert "&lt;script&gt;" in html
    assert "E0001" not in markdown
    assert "[1]" in markdown
    assert "[P1]" in markdown
    assert "[REF-" not in markdown
    assert "临床批准：否" in markdown


def test_v10_runtime_has_no_legacy_runtime_imports():
    package = Path(__file__).resolve().parents[1]
    banned_roots = {"core", "nodes", "schemas", "skills", "skills_sa", "skills_orchestrator"}
    checked = 0
    for path in package.rglob("*.py"):
        if "tests" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = {alias.name.split(".")[0] for alias in node.names}
                assert not roots & banned_roots, f"legacy import in {path}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in banned_roots, f"legacy import in {path}"
        checked += 1
    assert checked >= 8
