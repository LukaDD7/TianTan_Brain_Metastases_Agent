from pathlib import Path

from mdt_v10.fakes import FakeEvidenceProvider, FakeLLMProvider
from mdt_v10.models import RunConfig
from mdt_v10.pipeline import run_mdt


SYNTHETIC_CASE = (
    "SYNTHETIC CASE — engineering fixture only\n"
    "2026-01-01: Synthetic MRI report describes one brain lesion.\n"
    "No real patient or clinical recommendation is present.\n"
)


def run_case(
    tmp_path: Path,
    *,
    llm=None,
    evidence=None,
    config=None,
    text=SYNTHETIC_CASE,
):
    return run_mdt(
        text,
        (config or RunConfig()).model_copy(update={"provider": "fake", "model_name": "m0-fake-model"}),
        output_root=tmp_path / "runs",
        llm_provider=llm or FakeLLMProvider(),
        evidence_provider=evidence or FakeEvidenceProvider(),
    )
