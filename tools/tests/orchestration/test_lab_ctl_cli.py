"""Hermetic unit tests for the lab-ctl CLI entrypoint."""

import logging
from pathlib import Path
from typing import Any

import pytest
import yaml

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from buildfarm_tools.adapters import dotenv_loader
from buildfarm_tools.cli.lab_ctl import main
from tests.fakes import FakeDockerAdapter, FakeJenkinsAdapter, FakeSecretsProvisioner


def _seed_workspace_configs(workspace: Path) -> None:
    cfg = workspace / "submodules/ros_buildfarm_config"
    (cfg / "lyrical").mkdir(parents=True, exist_ok=True)
    idx = {
        "jenkins_url": "http://jenkins:8080",
        "notification_emails": [],
        "distributions": {"lyrical": {"notification_emails": []}},
        "prerequisites": {"debian_repository_keys": ["__LOCAL_REPO_GPG_PUBLIC_KEY__"]},
    }
    rel = {
        "notifications": {"emails": [], "maintainers": False},
        "target_repository": "http://repo/ubuntu/building",
        "repositories": {"keys": ["__LOCAL_REPO_GPG_PUBLIC_KEY__"]},
    }
    (cfg / "index.yaml").write_text(yaml.safe_dump(idx), encoding="utf-8")
    (cfg / "lyrical/release-build.yaml").write_text(yaml.safe_dump(rel), encoding="utf-8")


def test_lab_ctl_cli_bootstrap_wait_online_reconfigure_and_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(dotenv_loader, "DEFAULT_WORKSPACE_ENV", tmp_path / "none.env")
    _seed_workspace_configs(tmp_path)
    secret_pw = "lab-ctl-super-secret-pw-99"
    ini_path = tmp_path / "jenkins.ini"
    ini_path.write_text(
        adp.format_jenkins_ini("http://jenkins:8080", "admin", secret_pw), encoding="utf-8"
    )
    jenkins = FakeJenkinsAdapter(quieting_down=True)
    docker = FakeDockerAdapter()
    gen_cmds: list[list[str]] = []
    captured_j: dict[str, Any] = {}

    def _j_cls(url: str, **kw: Any) -> FakeJenkinsAdapter:
        captured_j.update(url=url, **kw)
        return jenkins

    kw: dict[str, Any] = {
        "environ": {},
        "jenkins_cls": _j_cls,
        "docker_factory": lambda: docker,
        "secrets_factory": lambda d, **skw: FakeSecretsProvisioner(
            secrets_dir=d, admin_password=secret_pw, redactor=skw.get("redactor")
        ),
        "job_generator_runner": lambda _ctx, cmd, _env: gen_cmds.append(list(cmd)),
    }
    base = ["--workspace-root", str(tmp_path), "--jenkins-ini", str(ini_path)]
    with caplog.at_level(logging.INFO):
        assert main([*base, "bootstrap", "--freestyle"], **kw) == 0
        jenkins.quieting_down = True
        assert main([*base, "wait-online", "--cancel-quiet-down"], **kw) == 0
        assert jenkins.quieting_down is False
        assert (
            main(
                [
                    *base,
                    "reconfigure-jobs",
                    "--pipeline-jobs",
                    "--orchestration-mode",
                    "wave-orchestrator",
                    "--docker-mode",
                    "shared-generator",
                ],
                **kw,
            )
            == 0
        )

    assert captured_j["username"] == "admin" and captured_j["allow_mutation"] is True
    assert len(gen_cmds) == 4
    assert secret_pw not in caplog.text


def test_lab_ctl_cli_rejects_non_local_jenkins_url(tmp_path: Path) -> None:
    with pytest.raises(core.SafetyViolationError):
        main(
            [
                "--workspace-root",
                str(tmp_path),
                "--jenkins-url",
                "https://build.ros2.org",
                "wait-online",
            ],
            environ={},
        )
