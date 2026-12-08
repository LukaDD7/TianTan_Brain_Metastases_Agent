from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import stat
import subprocess
import sys
from threading import Event

import pytest

from mdt_clean_core import Environment, tool_definitions
from mdt_clean_core.sources import json_digest, read_json


FIXTURE = Path(__file__).parent / "fixtures" / "synthetic_consultation.json"


def write_manifest(path, manifest):
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return path


def original(tmp_path, name, text, **metadata):
    path = tmp_path / name
    data = text.encode()
    path.write_bytes(data)
    return {"title": name, "path": name, "sha256": hashlib.sha256(data).hexdigest(),
            "available_at": "2031-02-03", **metadata}


def consultation(patient, *evidence):
    return {"consultation": "synthetic-test", "patient_key": "synthetic-test", "clinical_as_of": "2031-04-04",
            "knowledge_cutoff": "2031-03-31", "patient_sources": [{"patient_key": "synthetic-test", **patient}],
            "evidence_sources": list(evidence)}


def check_exact_replay_source(receipt):
    sources = {row["source"]: row for row in receipt["sources"]}
    for row in sources.values():
        data = Path(row["path"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == row["sha256"]
        text = data.decode()[row["start"]:row["end"]]
        assert hashlib.sha256(text.encode()).hexdigest() == row["text_sha256"]
    for call in receipt["calls"]:
        results = call["result"].get("matches", [call["result"]] if call["delivered"] else [])
        assert len(results) == len(call["delivered"])
        for result, location in zip(results, call["delivered"]):
            row = sources[location["source"]]
            raw = Path(row["path"]).read_bytes().decode()
            start, end = row["authorized_range"]
            assert start <= location["start"] < location["end"] <= end
            if call["tool"].startswith("read_"):
                assert (location["start"], location["end"]) == (row["start"], row["end"])
            assert result.get("excerpt", result.get("text")) == raw[location["start"]:location["end"]]


def test_actual_fixture_and_wire_contract():
    env = Environment(FIXTURE)
    view = env.model_input()
    patient = view["patient_sources"][0]
    assert "11 mm" in patient["text"]
    assert view["medical_evidence"][0]["type"] == "synthetic"
    assert "text" not in view["medical_evidence"][0]
    calls = {"search_patient": {"query": "灌注"}, "read_patient": {"source": patient["source"]},
             "search_evidence": {"query": "field map"}}
    evidence = env.search_evidence("field map")["matches"][0]["source"]
    assert view["medical_evidence"][0]["source"] == evidence
    calls["read_evidence"] = {"source": evidence}
    for tool in tool_definitions():
        function = tool["function"]
        name = function["name"]
        schema = function["parameters"]
        assert set(schema["properties"]) == set(calls[name]) == set(schema["required"])
        assert not schema["additionalProperties"]
        assert "error" not in env.call_tool(name, calls[name])
        assert env.call_tool(name, {**calls[name], "patient_id": "another"}) == {"error": "invalid_tool_arguments"}
    receipt = env.receipt()
    check_exact_replay_source(receipt)
    assert env.binding(evidence)["delivered_ranges"] == [[0, len(env.read_evidence(evidence)["text"])]]
    public = json.dumps({"input": view, "results": [call["result"] for call in receipt["calls"]]})
    assert '"path"' not in public and '"sha256"' not in public and '"consultation"' not in public


def test_cutoffs_and_authorized_range(tmp_path):
    source = "hidden-before\r\n已授权的肿瘤记录 😀\r\nhidden-after"
    start, end = source.index("已"), source.index("hidden-after")
    patient = original(tmp_path, "record.txt", source, range=[start, end])
    next_note = original(tmp_path, "new-note.txt", "future patient", available_at="2031-04-05")
    unknown_note = original(tmp_path, "unknown-note.txt", "undated patient", available_at=None)
    evidence = original(tmp_path, "paper.txt", "licensed evidence", type="paper", available_at="2031-03")
    future = original(tmp_path, "updated.txt", "new version evidence", type="label",
                      available_at="2031-04", published_at="2030")
    unknown = original(tmp_path, "date-unknown.txt", "undated evidence", type="guideline", available_at=None)
    published_later = original(tmp_path, "late.txt", "unpublished evidence", type="paper",
                               published_at="2031-05")
    manifest = consultation(patient, evidence, future, unknown, published_later)
    manifest["patient_sources"] += [{"patient_key": manifest["patient_key"], **row} for row in (next_note, unknown_note)]
    env = Environment(write_manifest(tmp_path / "case.json", manifest))
    p = env.model_input()["patient_sources"][0]
    assert p["text"] == "已授权的肿瘤记录 😀\r\n"
    assert env.read_patient(p["source"])["text"] == source[start:end]
    assert not env.search_patient("hidden")["matches"]
    assert not env.search_patient("future")["matches"]
    assert not env.search_patient("undated")["matches"]
    assert len(env.search_evidence("evidence")["matches"]) == 1
    assert {row["title"] for row in env.receipt()["held_sources"]} == {
        "new-note.txt", "unknown-note.txt", "updated.txt", "date-unknown.txt", "late.txt"}
    check_exact_replay_source(env.receipt())


def test_foreign_unknown_and_wrong_namespace_references(tmp_path):
    shared = original(tmp_path, "paper.txt", "shared finding", type="paper")
    a = original(tmp_path, "a.txt", "patient A")
    b = original(tmp_path, "b.txt", "patient B")
    first = Environment(write_manifest(tmp_path / "a.json", consultation(a, shared)))
    second = Environment(write_manifest(tmp_path / "b.json", consultation(b, shared)))
    p = first.model_input()["patient_sources"][0]["source"]
    e = first.search_evidence("finding")["matches"][0]["source"]
    for env, name, ref in ((first, "read_evidence", p), (first, "read_patient", e),
                           (second, "read_patient", p), (second, "read_evidence", e),
                           (first, "read_patient", "../b.txt"), (first, "read_evidence", "E-invented")):
        assert env.call_tool(name, {"source": ref}) == {"error": "source_not_available"}
    assert not first.search_patient("patient B")["matches"]
    assert not first.search_evidence("patient A")["matches"]
    assert first.call_tool("read_file", {"source": "b.txt"}) == {"error": "invalid_tool_arguments"}
    assert first.call_tool("search_patient", {"query": False, "source": p}) == {"error": "invalid_tool_arguments"}
    assert first.search_evidence(" \t ") == {"error": "invalid_tool_arguments"}
    assert first.search_evidence("x" * 201) == {"error": "invalid_tool_arguments"}
    assert first.search_evidence(float("nan")) == {"error": "invalid_tool_arguments"}
    assert first.receipt()["calls"][-1]["arguments"] is None
    with pytest.raises(ValueError, match="invalid JSON constant"):
        read_json(b'{"query": NaN}')
    assert second.search_evidence("finding")["matches"][0]["source"] != e


def test_exact_excerpt_neighbor_reads_and_citation_ranges(tmp_path):
    patient = original(tmp_path, "patient.txt", "clinical original")
    text = "a" * 4300 + " brain MRI " + "b" * 4300
    paper = original(tmp_path, "paper.txt", text, type="guideline", citation="DOI:10.example/test")
    env = Environment(write_manifest(tmp_path / "a.json", consultation(patient, paper)))
    hit = env.search_evidence("brain MRI")["matches"][0]
    assert "brain MRI" in hit["excerpt"]
    assert hit["part"] == "2/3"
    assert hit["citation"] == paper["citation"]
    with pytest.raises(KeyError, match="has not been delivered"):
        env.binding(hit["source"])
    with pytest.raises(KeyError, match="has not been delivered"):
        env.binding(hit["next_source"])
    ordered = [env.read_evidence(hit[key])["text"] for key in ("previous_source", "source", "next_source")]
    assert "".join(ordered) == text
    assert env.binding(hit["source"])["delivered_ranges"] == [[3600, 7200]]
    check_exact_replay_source(env.receipt())


def test_chunk_boundaries_and_catalog_access(tmp_path):
    patient = original(tmp_path, "patient.txt", "x" * 3595 + "brain MRI" + "x" * 30)
    papers = [original(tmp_path, f"paper_{index}.txt", "same evidence", type="paper") for index in range(6)]
    env = Environment(write_manifest(tmp_path / "a.json", consultation(patient, *papers)))
    hit = env.search_patient("brain MRI")["matches"][0]
    assert "brain MRI" in hit["excerpt"]
    assert env.read_patient(hit["source"])["text"].endswith("brain")
    assert env.read_patient(hit["next_source"])["text"].startswith(" MRI")
    matches = env.search_evidence("same evidence")
    assert len(matches["matches"]) == 5 and matches["more_matches"]
    catalog = env.model_input()["medical_evidence"]
    assert len(catalog) == 6
    assert env.read_evidence(catalog[-1]["source"])["text"] == "same evidence"
    check_exact_replay_source(env.receipt())


def test_disclosure_is_local_and_replay_preserves_order():
    original = Environment(FIXTURE)
    view = original.model_input()
    p = view["patient_sources"][0]["source"]
    e = view["medical_evidence"][0]["source"]
    env = Environment(FIXTURE)
    assert env.receipt()["model_input"] is None
    for source in (p, e):
        with pytest.raises(KeyError, match="has not been delivered"):
            env.binding(source)
    assert env.read_patient(p) == env.read_evidence(e) == {"error": "source_not_available"}
    env.model_input()
    assert env.read_patient(p)["text"] == view["patient_sources"][0]["text"]
    with pytest.raises(KeyError, match="has not been delivered"):
        env.binding(e)
    assert env.read_evidence(e)["text"]
    receipt = env.receipt()
    assert receipt["initial_input_after"] == 2
    assert Environment(FIXTURE).replay(receipt) == receipt


def test_fingerprint_replay_and_unchanged_calls(tmp_path):
    patient = original(tmp_path, "patient.txt", "not shown elsewhere")
    evidence = original(tmp_path, "paper.txt", "unique evidence", type="paper")
    manifest = consultation(patient, evidence)
    path = write_manifest(tmp_path / "a.json", manifest)
    env = Environment(path)
    returned = env.search_evidence("unique")
    returned["matches"].clear()
    env.search_patient("undocumented")
    env.read_evidence("invented")
    receipt = env.receipt()
    assert receipt["calls"][0]["result"]["matches"]
    assert Environment(path).replay(receipt) == receipt
    altered = deepcopy(receipt)
    altered["calls"].clear()
    with pytest.raises(ValueError, match="receipt fingerprint differs"):
        Environment(path).replay(altered)
    altered = deepcopy(receipt)
    altered["calls"][1]["result"]["matches"].append({"excerpt": "invented"})
    altered["receipt_sha256"] = json_digest({k: v for k, v in altered.items() if k != "receipt_sha256"})
    replay = Environment(path)
    with pytest.raises(ValueError, match="tool result differs"):
        replay.replay(altered)
    assert replay.receipt()["calls"] == []
    manifest["clinical_as_of"] = "2031-04-05"
    write_manifest(path, manifest)
    with pytest.raises(ValueError, match="snapshot"):
        Environment(path).replay(receipt)
    (tmp_path / evidence["path"]).write_text("changed bytes", encoding="utf-8")
    with pytest.raises(ValueError, match="fingerprint"):
        Environment(path)


def test_replay_is_atomic_with_live_calls(monkeypatch):
    captured = Environment(FIXTURE)
    captured.search_patient("灌注")
    receipt = captured.receipt()
    submitted = deepcopy(receipt)
    replay = Environment(FIXTURE)
    in_replay, release, in_call, live_search, release_live = (Event() for _ in range(5))
    search = replay._search

    def pause_replay(parts, query):
        if query == "灌注":
            in_replay.set()
            assert release.wait(5)
        else:
            live_search.set()
            assert release_live.wait(5)
        return search(parts, query)

    arguments = {"query": "照射"}

    def live_call():
        in_call.set()
        return replay.call_tool("search_patient", arguments)

    monkeypatch.setattr(replay, "_search", pause_replay)
    with ThreadPoolExecutor(max_workers=2) as threads:
        replay_job = threads.submit(replay.replay, submitted)
        try:
            assert in_replay.wait(5)
            submitted["calls"].clear()
            live_job = threads.submit(live_call)
            assert in_call.wait(5)
        finally:
            release.set()
        assert replay_job.result() == receipt
        try:
            assert live_search.wait(5)
            arguments["query"] = "changed while searching"
        finally:
            release_live.set()
        assert live_job.result()["matches"]
    assert len(replay.receipt()["calls"]) == 2
    assert replay.receipt()["calls"][-1]["arguments"] == {"query": "照射"}


def test_reject_artifacts_and_duplicate_manifest_fields(tmp_path):
    patient = original(tmp_path, "patient.txt", "patient text")
    wrong_case = consultation({**patient, "patient_key": "different", "path": "unread.txt"})
    with pytest.raises(ValueError, match="different patient"):
        Environment(write_manifest(tmp_path / "a.json", wrong_case))
    with pytest.raises(ValueError, match="medical evidence type"):
        Environment(write_manifest(tmp_path / "a.json", consultation(patient, {**patient, "type": "chair_draft"})))
    with pytest.raises(ValueError, match="must be separate"):
        Environment(write_manifest(tmp_path / "a.json", consultation(patient, {**patient, "type": "paper"})))
    path = tmp_path / "duplicate.json"
    path.write_text('{"consultation":"A","consultation":"B"}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        Environment(path)


def test_future_patient_cannot_be_reclassified(tmp_path):
    patient = original(tmp_path, "record.txt", "patient text")
    held = original(tmp_path, "held.txt", "future patient source", available_at="2031-05")
    copy = original(tmp_path, "copy.txt", "future patient source", type="paper")
    for row, evidence in ((held, copy), (held, {**copy, "path": held["path"]})):
        manifest = consultation(patient, evidence)
        manifest["patient_sources"].append({**row, "patient_key": manifest["patient_key"]})
        with pytest.raises(ValueError, match="must be separate"):
            Environment(write_manifest(tmp_path / "a.json", manifest))


def test_same_original_with_held_and_admitted_ranges(tmp_path):
    early, late = "pre-cutoff note\n", "post-cutoff note"
    patient = original(tmp_path, "record.txt", early + late, range=[0, len(early)])
    paper = original(tmp_path, "paper.txt", early + late + "\nE", type="paper", range=[0, len(early)])
    manifest = consultation(patient, paper)
    manifest["patient_sources"].append({
        **patient, "patient_key": manifest["patient_key"], "available_at": "2031-05",
        "range": [len(early), len(early + late)],
    })
    manifest["evidence_sources"].append({
        **paper, "available_at": "2031-06", "range": [len(early), len(early + late) + 2],
    })
    path = write_manifest(tmp_path / "case.json", manifest)
    env = Environment(path)
    view = env.model_input()
    assert view["patient_sources"][0]["text"] == early
    assert env.read_evidence(view["medical_evidence"][0]["source"])["text"] == early
    assert not env.search_patient("post-cutoff")["matches"]
    assert not env.search_evidence("post-cutoff")["matches"]
    for group in ("patient_sources", "evidence_sources"):
        conflict = deepcopy(manifest)
        conflict[group][-1]["range"][0] -= 1
        with pytest.raises(ValueError, match="conflicting availability"):
            Environment(write_manifest(path, conflict))
        conflict[group][-1]["sha256"] = "0" * 64
        with pytest.raises(ValueError, match="conflicting fingerprints"):
            Environment(write_manifest(path, conflict))


def test_cli_private_receipt_and_replay(tmp_path):
    output = tmp_path / "receipt.json"
    command = [sys.executable, "-m", "mdt_clean_core", str(FIXTURE)]
    run = subprocess.run([*command, "--call", "search_patient", "照射", "--output", str(output)],
                         capture_output=True, text=True, check=True)
    assert json.loads(run.stdout)["calls"] == 1
    assert "照射" not in run.stdout
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    replay = subprocess.run([*command, "--replay", str(output)], capture_output=True, text=True, check=True)
    assert json.loads(replay.stdout)["replay_verified"]
    duplicate = subprocess.run([*command, "--output", str(output)], capture_output=True, text=True)
    assert duplicate.returncode == 1
    assert len(json.loads(output.read_bytes())["calls"]) == 1
