"""Hermetic unit tests for prod_baseline_flow and the prod-baseline CLI."""

import json
import logging
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

from buildfarm_tools import core
from buildfarm_tools.adapters import dotenv_loader
from buildfarm_tools.cli.prod_baseline import main
from buildfarm_tools.orchestration import PROD_BASELINE_ARTIFACT, collect_prod_baseline
from tests.fakes import FakeArtifactStore, FakeClock, FakeJenkinsAdapter


def test_collect_prod_baseline_counts_lyrical_jobs_and_samples_section_timings() -> None:
    console = dedent(
        """\
        [2026-11-18T20:00:00.000Z] # BEGIN SECTION: Build Dockerfile - binarydeb task
        [2026-11-18T20:00:12.500Z] # END SECTION
        [2026-11-18T20:00:13.000Z] # BEGIN SECTION: Run Dockerfile - build binarydeb
        [2026-11-18T20:01:03.000Z] Package 'ros-lyrical-ament-package' version: 0.17.1-1resolute
        [2026-11-18T20:01:05.500Z] # END SECTION
        """
    )
    src_job = "Lsrc_uR__ament_package__ubuntu_resolute__source"
    bin_job = "Lbin_uR64__ament_package__ubuntu_resolute_amd64__binary"
    ver, secs = core.extract_package_version(console), core.parse_console_sections(console)
    jenkins = FakeJenkinsAdapter(
        allow_mutation=False,
        jobs=(
            src_job,
            "Lsrc_uR__ament_cmake_core__ubuntu_resolute__source",
            "Lsrc_uR__rclcpp__ubuntu_resolute__source",
            bin_job,
            "Lbin_uR64__ament_cmake_core__ubuntu_resolute_amd64__binary",
            "Lbin_uR64__ament_cmake__ubuntu_resolute_amd64__binary",
            "Lbin_uR64__rclcpp__ubuntu_resolute_amd64__binary",
            "Lrel_reconfigure-jobs",
            "Rbin_uN64__ament_package__ubuntu_noble_amd64__binary",
        ),
        builds=(
            core.BuildRecord(src_job, 3, "SUCCESS", 18.0),
            core.BuildRecord(bin_job, 7, "SUCCESS", 70.0),
            core.BuildRecord(bin_job, 8, "SUCCESS", 65.5, package_version=ver, sections=secs),
        ),
    )
    store = FakeArtifactStore()
    ctx = core.DeadlineContext.from_timeout(30.0, clock=FakeClock(100.0))

    res = collect_prod_baseline(
        ctx, jenkins_factory=lambda: jenkins, artifact_store=store, has_credentials=True
    )
    assert (res.status, res.sourcedeb_job_count, res.binarydeb_job_count) == ("ok", 3, 4)
    assert [(b.job_name, b.build_number) for b in res.sampled_builds] == [
        (src_job, 3),
        (bin_job, 8),
    ]
    assert res.sampled_builds[1].package_version == "0.17.1-1resolute"
    assert res.sampled_builds[1].sections == (
        core.SectionTiming("Build Dockerfile - binarydeb task", pytest.approx(12.5)),
        core.SectionTiming("Run Dockerfile - build binarydeb", pytest.approx(52.5)),
    )
    saved = store.read_json(PROD_BASELINE_ARTIFACT)
    assert saved is not None and saved["status"] == "ok" and saved["binarydeb_job_count"] == 4


def test_collect_prod_baseline_handles_http_503_strict_mode_and_safety_guards() -> None:
    blocked = FakeJenkinsAdapter(
        allow_mutation=False, error=core.JenkinsEndpointBlockedError("HTTP 503 block_api_endpoints")
    )
    store = FakeArtifactStore()
    ctx = core.DeadlineContext.from_timeout(30.0, clock=FakeClock(0.0))
    kw: dict[str, Any] = {
        "jenkins_factory": lambda: blocked,
        "artifact_store": store,
        "has_credentials": True,
    }

    res = collect_prod_baseline(ctx, **kw)
    assert res.status == "endpoint_blocked_503" and "503" in res.note
    assert store.read_json(PROD_BASELINE_ARTIFACT)["status"] == "endpoint_blocked_503"

    with pytest.raises(core.JenkinsEndpointBlockedError):
        collect_prod_baseline(ctx, allow_unavailable=False, **kw)
    with pytest.raises(core.SafetyViolationError):
        collect_prod_baseline(ctx, jenkins_url="ftp://bad", **kw)
    with pytest.raises(core.DeadlineExceededError):
        collect_prod_baseline(core.DeadlineContext.from_timeout(0.0, clock=FakeClock(5.0)), **kw)


def test_cli_missing_credentials_and_readonly_adapter_zero_secret_leakage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(dotenv_loader, "DEFAULT_WORKSPACE_ENV", tmp_path / "never.env")
    secret_tok = "synthetic-prod-token-998877"
    partial_env = tmp_path / "partial.env"
    partial_env.write_text(f"PROD_JENKINS_TOKEN={secret_tok}\n", encoding="utf-8")
    out1, out2 = tmp_path / "out1", tmp_path / "out2"

    with caplog.at_level(logging.INFO):
        rc = main(
            ["--env-file", str(partial_env), "--allow-unavailable", "--output-dir", str(out1)],
            environ={},
        )
    assert rc == 0
    raw_missing = (out1 / PROD_BASELINE_ARTIFACT).read_text(encoding="utf-8")
    assert json.loads(raw_missing)["status"] == "credentials_missing"

    with pytest.raises(core.JenkinsOperationError):
        main(["--env-file", str(partial_env), "--strict", "--output-dir", str(out1)], environ={})

    full_env = tmp_path / "full.env"
    full_env.write_text(
        f"PROD_JENKINS_USERNAME=syn\nPROD_JENKINS_TOKEN={secret_tok}\n", encoding="utf-8"
    )
    captured_kwargs: dict[str, Any] = {}

    def _fake_adapter_cls(url: str, **kwargs: Any) -> FakeJenkinsAdapter:
        captured_kwargs.update(url=url, **kwargs)
        return FakeJenkinsAdapter(
            allow_mutation=False, error=core.JenkinsEndpointBlockedError(f"503 token={secret_tok}")
        )

    rc_503 = main(
        ["--env-file", str(full_env), "--output-dir", str(out2)],
        environ={},
        adapter_cls=_fake_adapter_cls,
    )
    assert rc_503 == 0 and captured_kwargs["allow_mutation"] is False
    raw_503 = (out2 / PROD_BASELINE_ARTIFACT).read_text(encoding="utf-8")
    assert json.loads(raw_503)["status"] == "endpoint_blocked_503"

    captured = capsys.readouterr()
    for text in (raw_missing, raw_503, captured.out, captured.err, caplog.text):
        assert secret_tok not in text
