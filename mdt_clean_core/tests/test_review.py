import json
from pathlib import Path
import shutil

import httpx
import pytest

from mdt_clean_core import Environment
from mdt_clean_core.imaging_provider import BASE_URL, Boyue
from mdt_clean_core.mdt import role_artifacts, run_mdt
from mdt_clean_core.review import AUDIT_SECTIONS, replay_review, run_review, session
from mdt_clean_core.runner import specialist_view
from mdt_clean_core.sources import sha256
from mdt_clean_core.specialist import Inference, SECTIONS


FIXTURES = Path(__file__).with_name("fixtures")
FIXTURE = FIXTURES / "synthetic_oncology.json"


def reply(body, text, calls=None):
    message = {"role": "assistant", "content": text}
    if calls:
        message["tool_calls"] = calls
    return httpx.Response(200, json={"model": body["model"], "choices": [
        {"finish_reason": "tool_calls" if calls else "stop", "message": message}]})


def answer(sections, text):
    return "\n\n".join(f"## {label}\n\n{text}" for label in sections.values())


@pytest.mark.parametrize("audit_delivery", ["complete", "partial", "missing"])
def test_review_keeps_exact_drafts_and_replays(tmp_path, monkeypatch, audit_delivery):
    monkeypatch.setenv("BOYU_API_BASE", BASE_URL)
    monkeypatch.setenv("BOYU_API_KEY", "fixture-test-credential")
    original = tmp_path / "original"
    output = tmp_path / "review"
    env = Environment(FIXTURE)
    source_view = env.model_input()
    patient = source_view["patient_sources"][0]["source"]
    evidence = source_view["medical_evidence"][0]["source"]
    _, aliases = specialist_view(env, True)
    old_patient = next(alias for alias, source in aliases.items() if source == patient)
    audits = []

    def handler(request):
        body = json.loads(request.content)
        system, user, *history = body["messages"]
        view = json.loads(user["content"])
        context = view.get("clinical_context")
        if context is None:
            labels = next(labels for labels in SECTIONS.values()
                          if all(f"`## {label}`" in system["content"] for label in labels.values()))
            return reply(body, answer(labels, f"原始角色交付。[{old_patient}]"))
        assert context["original_citations"] == aliases
        if "report_under_review" in context:
            assert "audit_findings" not in context
            assert all("原始角色交付" in opinion["original_reply"] for opinion in view["specialist_opinions"])
            if not history:
                audits.append(context["report_under_review"])
                assert "../original/" not in context["report_under_review"]
                if audit_delivery == "missing":
                    return httpx.Response(400, json={"error": "synthetic failure"})
                if audit_delivery == "partial":
                    return reply(body, f"## 临床发现\n\n部分审核。[{patient}]")
                return reply(body, None, [{"id": "evidence", "type": "function", "function": {
                    "name": "read_evidence", "arguments": json.dumps({"source": evidence})}}])
            assert json.loads(history[-1]["content"])["source"] == evidence
            return reply(body, answer(AUDIT_SECTIONS, f"核查发现。[{patient}][{evidence}]"))
        assert "核查发现" in context["audit_findings"]
        if "chair_report" in context:
            return reply(body, answer(SECTIONS["oncology_pharmacy"], f"药学补查。[{patient}]"))
        assert context["original_report"] == audits[0]
        assert "药学补查" in str(context["specialist_verification"])
        return reply(body, answer(SECTIONS["chair"], f"修订主席判断。[{patient}]"))

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        provider = Boyue(client)
        run_mdt(FIXTURE, original, provider=provider, inference=Inference())
        frozen = (original / "report.md").read_bytes()
        inference = Inference(evidence="catalog")
        state = run_review(FIXTURE, original, output, provider=provider, auditor=inference,
                           reviser=inference if audit_delivery == "complete" else None,
                           verify_roles=("oncology_pharmacy",) if audit_delivery == "complete" else ())

    assert (original / "report.md").read_bytes() == frozen
    assert state["audit"]["delivery"] == audit_delivery
    assert replay_review(FIXTURE, original, output)["audit"]["replay_verified"]
    assert audits[0].encode() == frozen
    if audit_delivery == "missing":
        assert "reviewed_report_sha256" not in state["audit"]
    if audit_delivery != "complete":
        assert not (output / "report.md").exists()
        return

    revised = (output / "report.md").read_bytes()
    assert audits[1].encode() == revised
    assert state["reaudit"]["reviewed_report_sha256"] == sha256(revised)
    assert replay_review(FIXTURE, original, output)["reaudit"]["delivery"] == "complete"
    index = output / "review.md"
    original_index = index.read_bytes()
    index.write_bytes(original_index + b"Extra text\n")
    with pytest.raises(ValueError, match="审核索引"):
        replay_review(FIXTURE, original, output)
    original_link = output / "original"
    link_target = original_link.readlink()
    original_link.unlink()
    old_index = {key: value for key, value in state.items()
                 if key not in ("original_link", "revision_requested")}
    (output / "review.json").write_text(json.dumps(old_index), encoding="utf-8")
    with pytest.raises(ValueError, match="修订稿|审核索引"):
        replay_review(FIXTURE, original, output)
    original_link.symlink_to(link_target, target_is_directory=True)
    index.write_bytes(original_index)
    hidden_revision = {key: value for key, value in state.items()
                       if key not in ("revision", "reaudit", "revised_report_sha256")}
    (output / "review.json").write_text(json.dumps(hidden_revision), encoding="utf-8")
    with pytest.raises(ValueError, match="修订或复审材料"):
        replay_review(FIXTURE, original, output)
    analysis = output / "chair" / "analysis.md"
    original_analysis = analysis.read_bytes()
    analysis.write_bytes(original_analysis + b"Extra text\n")
    result = json.loads((output / "chair" / "result.json").read_text("utf-8"))
    state["revision"]["artifacts"] = role_artifacts(analysis.parent, result)
    (output / "review.json").write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(ValueError, match="交付正文"):
        replay_review(FIXTURE, original, output)
    analysis.write_bytes(original_analysis)
    state["revision"]["artifacts"] = role_artifacts(analysis.parent, result)
    (output / "review.json").write_text(json.dumps(state), encoding="utf-8")
    (output / "report.md").write_bytes(revised + b"Extra text\n")
    with pytest.raises(ValueError, match="修订稿"):
        replay_review(FIXTURE, original, output)


def test_review_rejects_changed_snapshot_before_dispatch(tmp_path):
    fixture_copy = tmp_path / "sources"
    shutil.copytree(FIXTURES, fixture_copy)
    manifest = fixture_copy / FIXTURE.name
    system = {**Environment(manifest).receipt(), "archived_snapshot": False}
    data = json.loads(manifest.read_text("utf-8"))
    data["knowledge_cutoff"] = "2031-04-07"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    directory = tmp_path / "audit"
    receipt, result = session(
        manifest, system, directory, role="auditor", prompt="审核", sections=AUDIT_SECTIONS,
        opinions=[], context={}, provider=None, inference=Inference(),
    )
    assert receipt["status"] == "runtime_error" and not receipt["replay_verified"]
    assert "授权快照不一致" in result["diagnostic"]
    assert not directory.exists()
