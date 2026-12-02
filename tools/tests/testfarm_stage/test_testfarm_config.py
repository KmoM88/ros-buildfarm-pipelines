"""Contract tests for the testfarm ros_buildfarm_config submodule and lyrical poc_fs."""

import subprocess
from pathlib import Path

import pytest
import yaml

from buildfarm_tools.core import TIER_1A_PACKAGES

REPO_ROOT = Path(__file__).resolve().parents[3]
UPSTREAM_BASE_SHA = "e8ac988"
TEST_BUILDING_REPO = "http://repo.test.ros2.org/ubuntu/building"
EXPECTED_REPOS = [TEST_BUILDING_REPO, "http://repo.ros2.org/ubuntu/building"]
EXPECTED_BRANCH = "testfarm/lyrical-option1a-pipeline-orchestrator"
FORBIDDEN_LOCAL_TOKENS = ("http://jenkins:8080", "http://repo/", "__LOCAL_REPO_GPG_PUBLIC_KEY__")


def _config_dir() -> Path:
    cfg_dir = REPO_ROOT / "submodules/testfarm/ros_buildfarm_config"
    if not (cfg_dir / "index.yaml").is_file():
        pytest.skip("testfarm/ros_buildfarm_config submodule not populated in worktree")
    return cfg_dir


def _assert_valid_pgp_keys(keys: list[str]) -> None:
    assert len(keys) == 2
    bodies: list[str] = []
    for key in keys:
        s = key.strip()
        assert s.startswith("-----BEGIN PGP PUBLIC KEY BLOCK-----")
        assert s.endswith("-----END PGP PUBLIC KEY BLOCK-----")
        bodies.append("".join(line for line in s.splitlines()[1:-1] if ":" not in line))
    assert len(bodies[0]) > 200 and len(bodies[1]) > 200 and bodies[0] != bodies[1]


def test_testfarm_config_ancestry_and_index_yaml() -> None:
    cfg_dir = _config_dir()
    ancestry = subprocess.run(
        ["git", "-C", str(cfg_dir), "merge-base", "--is-ancestor", UPSTREAM_BASE_SHA, "HEAD"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert ancestry.returncode == 0, ancestry.stderr
    raw = (cfg_dir / "index.yaml").read_text(encoding="utf-8")
    assert all(tok not in raw for tok in FORBIDDEN_LOCAL_TOKENS)
    assert "@" not in raw.split("debian_repository_keys:", 1)[0]
    idx = yaml.safe_load(raw)
    assert idx["jenkins_url"] == "https://build.test.ros2.org"
    assert (
        idx["rosdistro_index_url"]
        == "https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml"
    )
    assert idx["notification_emails"] == []
    assert all(d["notification_emails"] == [] for d in idx["distributions"].values())
    assert idx["status_page_repositories"]["default"] == [
        f"http://repo.test.ros2.org/ubuntu/{s}" for s in ("building", "testing", "main")
    ]
    assert idx["prerequisites"]["debian_repositories"] == EXPECTED_REPOS
    _assert_valid_pgp_keys(idx["prerequisites"]["debian_repository_keys"])
    assert idx["distributions"]["lyrical"]["release_builds"] == {
        "poc_fs": "lyrical/release-poc-fs.yaml"
    }


def test_testfarm_config_lyrical_release_poc_fs() -> None:
    raw = (_config_dir() / "lyrical/release-poc-fs.yaml").read_text(encoding="utf-8")
    assert all(tok not in raw for tok in FORBIDDEN_LOCAL_TOKENS)
    fs = yaml.safe_load(raw)
    assert (fs["type"], fs["version"]) == ("release-build", 2)
    assert fs["abi_incompatibility_assumed"] is True and fs["skip_ignored_packages"] is True
    assert fs["job_type"] == "freestyle" and fs["pipeline_jobs"] is False
    assert fs["isolate_by_build_name"] is True and fs["disable_cron_triggers"] is True
    assert fs["build_environment_variables"] == {"RTI_NC_LICENSE_ACCEPTED": "yes"}
    assert (fs["jenkins_binary_job_priority"], fs["jenkins_binary_job_timeout"]) == (81, 150)
    assert (fs["jenkins_source_job_priority"], fs["jenkins_source_job_timeout"]) == (71, 30)
    assert fs["notifications"] == {"emails": [], "maintainers": False}
    assert fs["package_dependency_behavior"] == {
        "include_test_dependencies": False,
        "run_package_tests": False,
    }
    assert fs["ros_buildfarm_repository_url"] == "https://github.com/KmoM88/ros_buildfarm.git"
    assert fs["ros_buildfarm_repository_version"] == EXPECTED_BRANCH
    assert tuple(fs["slice_packages"]) == TIER_1A_PACKAGES
    assert fs["sync"]["package_count"] == 13 and set(fs["sync"]["packages"]) == set(
        TIER_1A_PACKAGES
    )
    assert tuple(fs["sync"]["packages"]) == TIER_1A_PACKAGES
    assert fs["repositories"]["urls"] == EXPECTED_REPOS
    _assert_valid_pgp_keys(fs["repositories"]["keys"])
    assert fs["target_repository"] == TEST_BUILDING_REPO
    assert fs["targets"] == {"ubuntu": {"resolute": {"amd64": None}}}
    assert fs["upload_credential_id"] == "jenkins-agent"
