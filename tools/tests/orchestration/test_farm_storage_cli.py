"""Hermetic unit tests for the farm-storage CLI entrypoint."""

import logging
from pathlib import Path
from typing import Any

import pytest

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from buildfarm_tools.adapters import dotenv_loader
from buildfarm_tools.cli.farm_storage import main
from buildfarm_tools.orchestration import STORAGE_SNAPSHOTS_ARTIFACT
from tests.fakes import FakeDockerAdapter, FakeJenkinsAdapter, FakeRepreproAdapter


def test_farm_storage_cli_subcommands_ini_credentials_and_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(dotenv_loader, "DEFAULT_WORKSPACE_ENV", tmp_path / "none.env")
    secret_pw = "super-secret-lab-pw-4242"
    ini_path = tmp_path / "jenkins.ini"
    ini_path.write_text(
        adp.format_jenkins_ini("http://jenkins:8080", "admin", secret_pw), encoding="utf-8"
    )
    out_dir = tmp_path / "metrics"
    captured_j: dict[str, Any] = {}
    job = "Lsrc_uR__rmw__ubuntu_resolute__source"
    jenkins = FakeJenkinsAdapter(builds=[core.BuildRecord(job, n, "SUCCESS", 9.0) for n in (1, 2)])
    docker = FakeDockerAdapter(free_disk_bytes=75 * core.GIB, anonymous_volumes=2)
    reprepro = FakeRepreproAdapter(packages={"building": {"ros-lyrical-rmw", "ros-bootstrap"}})

    def _j_cls(url: str, **kw: Any) -> FakeJenkinsAdapter:
        captured_j.update(url=url, **kw)
        return jenkins

    kw: dict[str, Any] = {
        "environ": {},
        "jenkins_cls": _j_cls,
        "docker_factory": lambda: docker,
        "reprepro_factory": lambda _: reprepro,
    }
    base = ["--jenkins-ini", str(ini_path), "--output-dir", str(out_dir)]
    with caplog.at_level(logging.INFO):
        assert main([*base, "status"], **kw) == 0
        assert main([*base, "prune-jenkins-builds", "--keep-last", "1"], **kw) == 0
        assert main([*base, "reset-wave", "--pattern", "ros-lyrical-*"], **kw) == 0
        assert main([*base, "prune", "--mode", "warm-preserve"], **kw) == 0
        assert main([*base, "enforce-watermarks"], **kw) == 0

    assert captured_j["username"] == "admin" and captured_j["allow_mutation"] is True
    assert sorted(jenkins.builds[job]) == [2]
    assert reprepro.packages["building"] == {"ros-bootstrap"}
    assert docker.anonymous_volumes == 0
    snap_raw = (out_dir / STORAGE_SNAPSHOTS_ARTIFACT).read_text(encoding="utf-8")
    assert '"label": "status"' in snap_raw
    assert secret_pw not in caplog.text and secret_pw not in snap_raw


def test_farm_storage_cli_rejects_non_local_jenkins_and_missing_ini(tmp_path: Path) -> None:
    with pytest.raises(core.SafetyViolationError):
        main(["--jenkins-url", "https://build.ros2.org", "status"], environ={})
    with pytest.raises(FileNotFoundError):
        main(["--jenkins-ini", str(tmp_path / "missing.ini"), "status"], environ={})
