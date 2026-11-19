"""Hermetic unit tests for ReportingFlow and the metrics-report CLI entrypoint."""

import logging
from pathlib import Path

import pytest

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from buildfarm_tools import orchestration as orch
from buildfarm_tools.adapters import dotenv_loader
from buildfarm_tools.cli.metrics_report import main
from tests.fakes import FakeArtifactStore, FakeClock


def _seed_metrics(store: adp.ArtifactStorePort, secret: str = "s3cr3t-api-token-99") -> None:
    secs = (
        core.SectionTiming("Build Dockerfile - binarydeb task", 11.0),
        core.SectionTiming("Build Dockerfile - build binarydeb", 18.0),
        core.SectionTiming("Run Dockerfile - build binarydeb", 42.0),
    )
    src_rec = core.BuildRecord("Lsrc_uR__ament_package", 1, "SUCCESS", 14.0, 10.0, "0.17.1-1")
    bin_rec = core.BuildRecord(
        "Lbin_uR64__rclcpp", 2, "SUCCESS", 79.0, 25.0, "29.1.0-1", secs, 64.0
    )
    note = f"503 via https://bot:{secret}@build.ros2.org and token={secret}"
    prod = orch.ProdBaselineSummary(
        "endpoint_blocked_503", "https://build.ros2.org", 13, 13, (bin_rec,), note
    )
    store.write_json(orch.PROD_BASELINE_ARTIFACT, prod)
    for rec in (src_rec, bin_rec):
        store.append_jsonl(orch.BUILDS_ARTIFACT, rec)
    opt_lbl = "option-a-wave-orchestrator-shared-generator-and-base"
    w_fs = core.WaveSummary(
        "freestyle", core.DockerMode.BASELINE, 13, 13, 620.0, mean_compile_seconds=45.0
    )
    mode = core.DockerMode.SHARED_GENERATOR_AND_BASE
    w_opt = core.WaveSummary(opt_lbl, mode, 13, 13, 410.0, controller_heap_note=f"secret={secret}")
    for wave in (w_fs, w_opt):
        store.append_jsonl(orch.WAVES_ARTIFACT, wave)
    c_s2 = core.ChaosScenarioResult(
        core.ScenarioId.S2, "freestyle", 2, 0, 0.0, 4, 13, 30.8, 19.5, 4
    )
    c_s3 = core.ChaosScenarioResult(
        core.ScenarioId.S3, opt_lbl, 2, 2, 100.0, 13, 13, 100.0, 21.0, 13
    )
    for ch in (c_s2, c_s3):
        store.append_jsonl(orch.CHAOS_RESULTS_ARTIFACT, ch)
    pre = core.StorageSnapshot("s4-pre-prune", 80 * core.GIB, 90 * core.GIB, 70 * core.GIB, 4, True)
    post = core.StorageSnapshot(
        "s4-post-prune", 81 * core.GIB, 94 * core.GIB, 71 * core.GIB, 0, True
    )
    for snap in (pre, post):
        store.append_jsonl(orch.STORAGE_SNAPSHOTS_ARTIFACT, snap)


def test_reporting_flow_renders_s1_s4_tables_scrubs_secrets_and_checks_deadline() -> None:
    secret = "registered-custom-secret-8844"
    redactor = adp.RedactingFilter()
    redactor.register_secret(secret)
    store = FakeArtifactStore(redactor=None)
    _seed_metrics(store, secret=secret)
    ctx = core.DeadlineContext.from_timeout(30.0, clock=FakeClock(0.0))

    flow = orch.ReportingFlow(store, redactor=redactor)
    report = flow.generate_report(ctx)
    md = report.markdown

    assert store.files[orch.DEFAULT_REPORT_PATH] == md
    assert core.format_s1_comparison_table(report.bundle.waves).replace(secret, "[REDACTED]") in md
    assert core.format_chaos_table(report.bundle.chaos_results) in md
    assert "endpoint_blocked_503" in md and "`rclcpp`" in md and "`2` builds" in md
    assert "S4 Reclamation Delta (`s4-pre-prune` -> `s4-post-prune`)" in md
    assert "anonymous DinD volumes `4 -> 0`" in md and "`reprepro` integrity `PASS`" in md
    assert secret not in md and "[REDACTED]" in md and len(md.splitlines()) <= 160

    empty_report = orch.ReportingFlow(FakeArtifactStore(), redactor=redactor).generate_report(ctx)
    assert "No `waves.jsonl`" in empty_report.markdown
    with pytest.raises(core.DeadlineExceededError):
        flow.generate_report(core.DeadlineContext.from_timeout(0.0, clock=FakeClock(10.0)))


def test_metrics_report_cli_writes_atomic_markdown_and_redacts_env_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(dotenv_loader, "DEFAULT_WORKSPACE_ENV", tmp_path / "missing.env")
    env_secret = "cli-env-secret-value-5566"
    env_f = tmp_path / "custom.env"
    env_f.write_text(f"PROD_JENKINS_TOKEN={env_secret}\n", encoding="utf-8")
    m_dir, out_f = tmp_path / "artifacts/metrics", tmp_path / "docs/reports/report.md"
    _seed_metrics(adp.FilesystemArtifactStore(m_dir), secret=env_secret)

    argv = ["--metrics-dir", str(m_dir), "--output", str(out_f), "--env-file", str(env_f)]
    with caplog.at_level(logging.INFO):
        assert main(argv, environ={}) == 0
    content = out_f.read_text(encoding="utf-8")
    assert "option-a-wave-orchestrator-shared-generator-and-base" in content and "100.0%" in content
    assert env_secret not in content and env_secret not in caplog.text
