"""Hermetic unit tests for the chaos-runner CLI entrypoint."""

import logging
from pathlib import Path
from typing import Any

import pytest
import yaml

from buildfarm_tools import core
from buildfarm_tools.adapters import dotenv_loader
from buildfarm_tools.cli.chaos_runner import main
from buildfarm_tools.orchestration import STORAGE_SNAPSHOTS_ARTIFACT
from tests import fakes


def _seed_ws(ws: Path) -> None:
    cfg = ws / "submodules/ros_buildfarm_config"
    (cfg / "lyrical").mkdir(parents=True, exist_ok=True)
    keys = ["__LOCAL_REPO_GPG_PUBLIC_KEY__"]
    idx = {
        "jenkins_url": "http://jenkins:8080",
        "notification_emails": [],
        "distributions": {"lyrical": {"notification_emails": []}},
        "prerequisites": {"debian_repository_keys": keys},
    }
    rel = {
        "notifications": {"emails": [], "maintainers": False},
        "target_repository": "http://repo/ubuntu/building",
        "repositories": {"keys": keys},
    }
    (cfg / "index.yaml").write_text(yaml.safe_dump(idx), "utf-8")
    (cfg / "lyrical/release-build.yaml").write_text(yaml.safe_dump(rel), "utf-8")


def test_chaos_runner_cli_flags_secret_redaction_and_safety_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(dotenv_loader, "DEFAULT_WORKSPACE_ENV", tmp_path / "none.env")
    _seed_ws(tmp_path)
    secret_pw = "chaos-cli-secret-token-77"
    jenkins = fakes.FakeJenkinsAdapter()
    docker = fakes.FakeDockerAdapter(anonymous_volumes=2)
    reprepro = fakes.FakeRepreproAdapter()
    captured: dict[str, Any] = {}

    def _j_cls(url: str, **kw: Any) -> fakes.FakeJenkinsAdapter:
        captured.update(url=url, **kw)
        return jenkins

    out_dir = tmp_path / "metrics"
    with caplog.at_level(logging.INFO):
        rc = main(
            [
                "--scenario",
                "S4",
                "--pipeline-jobs",
                "--orchestration-mode",
                "wave-orchestrator",
                "--docker-mode",
                "shared-generator",
                "--workspace-root",
                str(tmp_path),
                "--output-dir",
                str(out_dir),
            ],
            environ={},
            jenkins_cls=_j_cls,
            docker_factory=lambda: docker,
            reprepro_factory=lambda _d: reprepro,
            secrets_factory=lambda d, **sk: fakes.FakeSecretsProvisioner(
                secrets_dir=d, admin_password=secret_pw, redactor=sk.get("redactor")
            ),
        )
    assert rc == 0
    assert captured["allow_mutation"] is True and captured["username"] == "admin"
    assert secret_pw not in caplog.text
    assert (out_dir / STORAGE_SNAPSHOTS_ARTIFACT).is_file()

    with pytest.raises(core.SafetyViolationError):
        main(
            ["--scenario", "S4", "--jenkins-url", "https://build.ros2.org"],
            environ={},
        )
