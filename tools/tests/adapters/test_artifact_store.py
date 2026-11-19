"""Hermetic unit tests for FilesystemArtifactStore atomic persistence and redaction."""

from pathlib import Path

from buildfarm_tools.adapters.artifact_store import FilesystemArtifactStore
from buildfarm_tools.adapters.logging_redactor import RedactingFilter
from buildfarm_tools.core.models import BuildRecord, DockerMode, SectionTiming, WaveSummary


def test_artifact_store_json_jsonl_csv_markdown_and_zero_tempfiles(tmp_path: Path) -> None:
    redactor = RedactingFilter()
    redactor.register_secret("top-secret-token-777")
    store = FilesystemArtifactStore(tmp_path, redactor=redactor)
    assert store.read_json("missing.json") is None and store.read_jsonl("missing.jsonl") == []

    rec = BuildRecord(
        "Lbin_uR64__rcl", 4, "SUCCESS", 42.5, sections=(SectionTiming("compile", 30.0),)
    )
    store.write_json("baseline/prod.json", {"note": "tok=top-secret-token-777", "sample": rec})
    loaded = store.read_json("baseline/prod.json")
    assert loaded is not None and loaded["note"] == "tok=[REDACTED]"
    assert loaded["sample"]["sections"] == [{"duration_seconds": 30.0, "name": "compile"}]

    waves = (
        WaveSummary("Freestyle", DockerMode.BASELINE, 13, 13, 600.0),
        WaveSummary("Option A", DockerMode.SHARED_GENERATOR_AND_BASE, 13, 13, 410.0),
    )
    for w in waves:
        store.append_jsonl("metrics/waves.jsonl", w)
    assert [w["label"] for w in store.read_jsonl("metrics/waves.jsonl")] == [
        "Freestyle",
        "Option A",
    ]

    csv_lines = store.write_csv("metrics/waves.csv", waves).read_text(encoding="utf-8").splitlines()
    assert csv_lines[0].startswith("label,docker_mode") and len(csv_lines) == 3

    md_path = store.write_markdown("reports/r.md", "password=mySec99 top-secret-token-777\n")
    md = md_path.read_text()
    assert (md_path.stat().st_mode & 0o777) == 0o644
    assert "mySec99" not in md and "top-secret-token-777" not in md and "password=[REDACTED]" in md
    assert [p for p in tmp_path.rglob("*") if p.name.startswith(".")] == []
