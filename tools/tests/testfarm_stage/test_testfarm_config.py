"""Contract tests for the testfarm ros_buildfarm_config submodule (poc_fs and poc_pipe)."""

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
        "poc_fs": "lyrical/release-poc-fs.yaml",
        "poc_pipe": "lyrical/release-poc-pipe.yaml",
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


def test_testfarm_config_lyrical_release_poc_pipe_and_parity() -> None:
    cfg_dir = _config_dir()
    fs = yaml.safe_load((cfg_dir / "lyrical/release-poc-fs.yaml").read_text(encoding="utf-8"))
    raw_pipe = (cfg_dir / "lyrical/release-poc-pipe.yaml").read_text(encoding="utf-8")
    assert all(tok not in raw_pipe for tok in FORBIDDEN_LOCAL_TOKENS)
    pipe_data = yaml.safe_load(raw_pipe)
    assert pipe_data["job_type"] == "pipeline"
    assert pipe_data["pipeline_jobs"] is True
    assert pipe_data["orchestration_mode"] == "wave-orchestrator"
    assert pipe_data["docker_mode"] == "baseline"
    assert pipe_data["upload_mode"] == "publish-over-ssh"
    assert pipe_data["ssh_config_name"] == "repo"
    assert pipe_data["pipeline_library_name"] == "ros-buildfarm-pipelines"
    assert pipe_data["pipeline_library_version"] == "main"
    assert "docker_base_image_override" not in pipe_data
    assert "prebaked_base_image" not in pipe_data
    shared_keys = (
        "type",
        "version",
        "abi_incompatibility_assumed",
        "skip_ignored_packages",
        "isolate_by_build_name",
        "disable_cron_triggers",
        "build_environment_variables",
        "jenkins_binary_job_priority",
        "jenkins_binary_job_timeout",
        "jenkins_source_job_priority",
        "jenkins_source_job_timeout",
        "notifications",
        "package_dependency_behavior",
        "ros_buildfarm_repository_url",
        "ros_buildfarm_repository_version",
        "slice_packages",
        "sync",
        "repositories",
        "target_repository",
        "targets",
        "upload_credential_id",
    )
    for key in shared_keys:
        assert pipe_data[key] == fs[key], f"Mismatch on shared key {key!r}"
    pipeline_only_keys = {
        "orchestration_mode",
        "docker_mode",
        "upload_mode",
        "ssh_config_name",
        "pipeline_library_name",
        "pipeline_library_version",
    }
    assert set(pipe_data) - set(fs) == pipeline_only_keys
    assert set(fs) - set(pipe_data) == set()
