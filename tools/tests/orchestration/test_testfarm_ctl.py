"""Hermetic unit tests for testfarm-ctl CLI, overlap detection, and testfarm prefix guards."""

from pathlib import Path

import pytest
from fakes import FakeJenkinsAdapter

from buildfarm_tools.adapters.jenkins_adapter import ControllerInventory
from buildfarm_tools.cli import testfarm_ctl
from buildfarm_tools.core.errors import SafetyViolationError
from buildfarm_tools.orchestration.testfarm_flow import classify_jobs


def test_classify_and_testfarm_inspect_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env_file = tmp_path / ".env"
    secret = "super-secret-testfarm-token-9999"
    env_file.write_text(
        f'JENKINS_URL="https://build.test.ros2.org"\n'
        f'TEST_BUILDFARM_USER="kmom88"\n'
        f'TEST_BUILDFARM_TOKEN="{secret}"\n',
        encoding="utf-8",
    )
    inv = ControllerInventory(
        version="2.580.1",
        quieting_down=False,
        views=("All", "Jbin_uN64"),
        installed_plugins={"workflow-job": "1400.v7fd111b_ec82f", "credentials-binding": "681.v"},
        label_executors={"buildagent": 4, "building_repository": 1},
        total_executors=5,
        online_nodes=3,
        total_nodes=3,
    )
    fake = FakeJenkinsAdapter(
        jobs=[
            "Jsrc_uN__rcutils__ubuntu_noble__source",
            "Jbin_uN64__rcutils__ubuntu_noble_amd64__binary",
            "Jrel_trigger-jobs",
            "Ici__infra_ubuntu_noble_amd64",
        ],
        inventory=inv,
        allow_mutation=False,
    )
    by_letter, by_fam = classify_jobs(fake.list_job_names())
    assert by_letter == {"I": 1, "J": 3} and by_fam == {"bin": 1, "ci": 1, "rel": 1, "src": 1}

    out_dir = tmp_path / "out"
    rc = testfarm_ctl.main(
        ["--env-file", str(env_file), "--output-dir", str(out_dir), "inspect"],
        environ={},
        adapter_cls=lambda *_a, **_kw: fake,
    )
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "2.580.1" in stdout and "workflow-job: INSTALLED" in stdout
    assert "workflow-cps: MISSING" in stdout
    assert "Lbin_poc_pipe_" in stdout and "FREE" in stdout
    assert secret not in stdout
    saved_json = (out_dir / "inventory.json").read_text(encoding="utf-8")
    assert '"total_jobs": 4' in saved_json and secret not in saved_json

    assert (
        testfarm_ctl.main(
            ["--env-file", str(env_file), "check-overlap", "--prefix", "Lbin_poc_pipe_"],
            environ={},
            adapter_cls=lambda *_a, **_kw: fake,
        )
        == 0
    )
    assert (
        testfarm_ctl.main(
            ["--env-file", str(env_file), "check-overlap", "--prefix", "Jbin_"],
            environ={},
            adapter_cls=lambda *_a, **_kw: fake,
        )
        == 1
    )


def test_prod_buildfarm_remains_strictly_readonly_even_in_testfarm_cli(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        'JENKINS_URL="https://build.ros2.org"\n'
        'TEST_BUILDFARM_USER="kmom88"\n'
        'TEST_BUILDFARM_TOKEN="tok-123456"\n',
        encoding="utf-8",
    )
    with pytest.raises(SafetyViolationError, match="strictly read-only"):
        testfarm_ctl.main(
            ["--env-file", str(env_file), "verify-auth", "--check-write-crumb"],
            environ={},
        )
