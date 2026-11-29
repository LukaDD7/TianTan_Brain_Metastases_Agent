"""Focused A–C checks using synthetic sources and deterministic providers only."""
import hashlib
import json

from mdt_v10.evidence import retrieve_once
from mdt_v10.fakes import FakeLLMProvider
from mdt_v10.llm import RequestBudget
from mdt_v10.models import ClinicalDraft, EvidenceCandidate, MolecularQuery, RetrievalQuery, RunConfig
from mdt_v10.pipeline import draft_digest
from mdt_v10.render import render_html, render_markdown
from mdt_v10.retrieval import LiveEvidenceProvider
from .helpers import run_case
from .test_adversarial_regressions import MutatingProvider, material_review, LimitationOnlyRevisionProvider


class SyntheticLocal:
    def __init__(self, shared=False):
        self.shared = shared
        self.reads = []

    def search(self, query, **kwargs):
        return [("shared" if self.shared else query, rank) for rank in range(3)]

    def passage_key(self, hit):
        return hit

    def read(self, hit, **kwargs):
        self.reads.append(hit)
        return EvidenceCandidate(source_type="guideline", title="Synthetic guideline",
                                 locator=f"synthetic:{hit}", excerpt=f"Synthetic paragraph {hit}")


class SyntheticSources(LiveEvidenceProvider):
    test_only = True

    def __init__(self, *, enabled=("pubmed", "label", "oncokb"), shared=False):
        super().__init__(None, external_tools=enabled)
        self.local = SyntheticLocal(shared)

    def _pubmed(self, query, budget, cutoff):
        budget.run_tool("pubmed_search", lambda timeout: None)
        return [budget.run_tool("pubmed_abstract_read", lambda timeout: EvidenceCandidate(
            source_type="paper", title="Synthetic abstract", locator="synthetic:paper", excerpt="Synthetic abstract."))]

    def _label(self, query, budget, cutoff):
        return [budget.run_tool("openfda_label_read", lambda timeout: EvidenceCandidate(
            source_type="label", title="Synthetic label", locator="synthetic:label", excerpt="Synthetic label."))]

    def _oncokb(self, query, budget, cutoff):
        return [budget.run_tool("oncokb_annotate", lambda timeout: EvidenceCandidate(
            source_type="database", title="Synthetic annotation", locator="synthetic:database", excerpt="Synthetic annotation."))]


def five_queries():
    queries = [RetrievalQuery(query=f"Synthetic question {index}", intent="Synthetic clinical question",
                              source_types=["guideline"]) for index in range(5)]
    queries[0] = queries[0].model_copy(update={"source_types": ["guideline", "paper"], "external_terms": ["brain metastases"]})
    queries[1] = queries[1].model_copy(update={"source_types": ["guideline", "label"], "label_drug": "afatinib"})
    queries[2] = queries[2].model_copy(update={"source_types": ["guideline", "database"], "molecular": MolecularQuery(
        gene="EGFR", alteration="L858R", tumor_type="Non-Small Cell Lung Cancer")})
    return queries


def test_five_guideline_questions_cannot_squeeze_out_planned_external_operations(monkeypatch):
    monkeypatch.setenv("ONCOKB_API_KEY", "synthetic-key")
    config = RunConfig(provider="fake")
    budget = RequestBudget(config)
    budget.run_tool("local_guideline_catalog", lambda timeout: [])
    provider = SyntheticSources()
    result = retrieve_once(five_queries(), provider, config, budget)
    operations = [item.operation for item in budget.tool_operations]
    assert len(operations) == 20
    assert operations[1:11] == ["local_guideline_search", "local_guideline_read"] * 5
    assert operations[11:15] == ["pubmed_search", "pubmed_abstract_read", "openfda_label_read", "oncokb_annotate"]
    assert operations[15:] == ["local_guideline_read"] * 5
    assert {item.source_type for item in result.evidence} == {"guideline", "paper", "label", "database"}
    assert not result.failures
    assert all(step.evidence_ids for step in result.plan if step.phase in {"baseline", "external"})
    assert all(step.phase == "supplement" for step in result.plan if step.status == "skipped")
    assert all(step.reason for step in result.plan if step.status == "skipped")


def test_disabled_external_budget_returns_to_local_and_duplicate_reads_are_reused():
    provider = SyntheticSources(enabled=(), shared=True)
    config = RunConfig(provider="fake")
    result = retrieve_once(five_queries(), provider, config)
    assert len(provider.local.reads) == len(set(provider.local.reads)) == 3
    assert result.tool_calls == 8  # five searches, three unique reads
    assert result.deduplicated_reads == 12
    assert len(result.evidence) == 3
    assert all(step.status == "skipped" and "not enabled" in step.reason for step in result.plan if step.phase == "external")
    assert all(step.status in {"completed", "reused"} for step in result.plan if step.phase == "supplement")


def test_redundant_markers_are_normalized_before_review_and_selected_hash_matches(tmp_path):
    class Capture(MutatingProvider):
        def __init__(self):
            def annotate(value):
                value["actions"][0]["rationale"] = "Synthetic explanation [E0001]."
                value["sections"][0]["evidence_ids"] = ["E0001"]
                value["sections"][0]["content"] = "Synthetic source (E0001)."
            super().__init__("synthesize", annotate)
        def complete(self, **kwargs):
            if kwargs["stage"] == "review":
                self.reviewed = json.loads(kwargs["prompt"].rsplit("\n\n输入：\n", 1)[1])["draft"]
            return super().complete(**kwargs)
    provider = Capture()
    result = run_case(tmp_path, llm=provider)
    selected = json.loads((result.run_dir / "draft.json").read_text())
    assert provider.reviewed == selected
    assert "E0001" not in selected["actions"][0]["rationale"]
    assert selected["actions"][0]["evidence_ids"] == ["E0001"]
    assert len(result.metadata.citation_normalizations) == 2
    assert result.metadata.selected_draft_sha256 == draft_digest(ClinicalDraft.model_validate(selected))
    for renderer in (render_markdown, render_html):
        assert "外部证据：[1]" in renderer(result.report)
    assert len(result.metadata.model_calls) == 3


def test_invalid_ids_are_visible_in_research_view_but_not_treated_as_sources(tmp_path):
    def invalidate(value):
        value["limitations"].append("Invalid citation [E9999]")
    result = run_case(tmp_path, llm=MutatingProvider("synthesize", invalidate))
    assert result.metadata.draft_evaluable and result.metadata.draft_review_available
    assert not result.metadata.decision_report_available and result.exit_code == 2
    evaluation = (result.run_dir / "draft_review.html").read_text()
    assert "【无效引用：E9999】" in evaluation
    assert "[9999]" not in evaluation
    assert result.metadata.selected_draft_sha256 in evaluation
    assert result.metadata.draft_review_sha256 == hashlib.sha256(evaluation.encode()).hexdigest()
    assert "AI 研究草稿" in evaluation and "不可直接执行" in evaluation
    assert "临床批准：否" in evaluation
    assert "合成行动" in evaluation
    assert result.report.actions == []


def test_real_semantic_finding_still_withholds_default_but_evaluation_uses_selected_revision(tmp_path):
    provider = LimitationOnlyRevisionProvider()
    provider.queue("review", material_review())
    provider.queue("re_review", material_review())
    result = run_case(tmp_path, llm=provider)
    assert result.metadata.revision_attempted and len(result.metadata.model_calls) == 5
    assert result.metadata.review_status == "unresolved_material_findings"
    assert result.report.actions == [] and result.exit_code == 2
    draft = ClinicalDraft.model_validate_json((result.run_dir / "draft.json").read_text())
    review = json.loads((result.run_dir / "review.json").read_text())
    assert draft_digest(draft) == review["draft_sha256"] == result.metadata.selected_draft_sha256
    assert draft_digest(draft) in (result.run_dir / "draft_review.html").read_text()


def test_no_evaluation_artifact_when_no_valid_draft_exists(tmp_path):
    provider = FakeLLMProvider()
    provider.queue("synthesize", TimeoutError("synthetic timeout"))
    result = run_case(tmp_path, llm=provider)
    assert not result.metadata.draft_evaluable
    assert not result.metadata.draft_review_available
    assert not (result.run_dir / "draft_review.html").exists()


def test_different_pubmed_queries_reuse_an_already_read_abstract(monkeypatch):
    import httpx
    from mdt_v10 import http
    calls = []
    def respond(method, url, **kwargs):
        calls.append(url)
        if "esearch" in url:
            return httpx.Response(200, json={"esearchresult": {"idlist": ["12345"]}})
        return httpx.Response(200, content=b"<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>12345</PMID><Article><ArticleTitle>Synthetic source</ArticleTitle><Abstract><AbstractText>Synthetic abstract only.</AbstractText></Abstract></Article></MedlineCitation></PubmedArticle></PubmedArticleSet>")
    monkeypatch.setattr(http, "request", respond)
    provider = LiveEvidenceProvider(None, external_tools=["pubmed"])
    queries = [RetrievalQuery(query=f"Synthetic question {i}", intent="Synthetic", source_types=["paper"], external_terms=[term])
               for i, term in enumerate(["brain metastases", "local therapy"])]
    result = retrieve_once(queries, provider, RunConfig())
    assert result.tool_calls == len(calls) == 3  # two searches, one shared read
    assert result.deduplicated_reads == 1
    assert result.plan[0].evidence_ids == result.plan[1].evidence_ids == ["E0001"]
    assert not result.failures


def test_research_artifact_write_failure_cannot_leave_a_successful_receipt(tmp_path, monkeypatch):
    import mdt_v10.pipeline as pipeline
    original = pipeline.atomic_write_text
    def fail_research(path, content):
        if path.name == "draft_review.html":
            raise OSError("synthetic research output failure")
        return original(path, content)
    monkeypatch.setattr(pipeline, "atomic_write_text", fail_research)
    result = run_case(tmp_path)
    assert result.exit_code == 1
    assert not result.metadata.draft_review_available
    assert not result.metadata.decision_report_available
    assert not any((result.run_dir / name).exists() for name in ("report.json", "report.html", "draft_review.html"))
    assert json.loads((result.run_dir / "run.json").read_text())["execution_status"] == "failed"
