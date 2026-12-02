"""Contract tests for forked buildfarm submodules, Chef Ruby syntax, and lyrical YAML."""

import configparser
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from buildfarm_tools.core import TIER_1A_PACKAGES, SafetyPolicy

REPO_ROOT = Path(__file__).resolve().parents[3]
EXPECTED_BRANCHES = {
    "cookbook-ros-buildfarm": "rossif/lyrical-pipelines-iter1",
    "ros_buildfarm": "rossif/lyrical-pipelines-iter2",
    "ros_buildfarm_config": "rossif/lyrical-pipelines-iter1",
    "testfarm/cookbook-ros-buildfarm": "testfarm/lyrical-option1a-pipeline-orchestrator",
    "testfarm/ros_buildfarm_config": "testfarm/lyrical-option1a-pipeline-orchestrator",
    "testfarm/ros_buildfarm": "testfarm/lyrical-option1a-pipeline-orchestrator",
}
EXPECTED_PLUGINS = {
    "pipeline-build-step": "605.v00486e8f4b_3e",
    "pipeline-stage-step": "345.va_96187909426",
    "workflow-basic-steps": "1129.v60e3c7e6654d",
    "workflow-durable-task-step": "1479.v56e587f413a_7",
}
MODIFIED_RUBY_FILES = (
    "attributes/plugins.rb",
    "attributes/jenkins.rb",
    "recipes/jenkins.rb",
    "attributes/default.rb",
    "attributes/agent.rb",
    "recipes/agent.rb",
    "recipes/repo.rb",
    "recipes/security-patches.rb",
)


def test_gitmodules_uses_kmom88_forks_only() -> None:
    gitmodules_path = REPO_ROOT / ".gitmodules"
    raw = gitmodules_path.read_text(encoding="utf-8")
    assert "ros-infrastructure" not in raw and "github.com/ros2/" not in raw
    parser = configparser.ConfigParser()
    parser.read_string(raw)
    expected_sections = [f'submodule "submodules/{name}"' for name in EXPECTED_BRANCHES]
    assert parser.sections() == expected_sections
    for name, expected_branch in EXPECTED_BRANCHES.items():
        sec = parser[f'submodule "submodules/{name}"']
        repo_name = name.rsplit("/", 1)[-1]
        assert sec["path"] == f"submodules/{name}"
        assert sec["url"] == f"https://github.com/KmoM88/{repo_name}.git"
        assert sec["branch"] == expected_branch


def test_cookbook_ruby_syntax_plugins_and_templates() -> None:
    cookbook_dir = REPO_ROOT / "submodules/cookbook-ros-buildfarm"
    if not (cookbook_dir / "metadata.rb").is_file():
        pytest.skip("cookbook-ros-buildfarm submodule not populated in worktree")
    ruby_bin = shutil.which("ruby")
    if ruby_bin is not None:
        for rel in MODIFIED_RUBY_FILES:
            proc = subprocess.run(
                [ruby_bin, "-c", str(cookbook_dir / rel)],
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            assert proc.returncode == 0, proc.stderr

    plugins_text = (cookbook_dir / "attributes/plugins.rb").read_text(encoding="utf-8")
    pairs = dict(re.findall(r'^\s*"([^"]+)"\s*=>\s*"([^"]+)",', plugins_text, re.MULTILINE))
    assert list(pairs) == sorted(pairs)
    for name, version in EXPECTED_PLUGINS.items():
        assert pairs.get(name) == version

    jenkins_erb = (cookbook_dir / "templates/jenkins/jenkins.yaml.erb").read_text(encoding="utf-8")
    for token in (
        "@disk_space_free_threshold",
        "@disk_space_warning_threshold",
        "@timestamper_all_pipelines",
        "globalDefaultFlowDurabilityLevel:",
        "@pipeline_durability_hint",
        "globalLibraries:",
        'name: "ros-buildfarm-pipelines"',
        "@pipeline_shared_lib_remote",
    ):
        assert token in jenkins_erb
    daemon_erb = (cookbook_dir / "templates/docker-daemon.json.erb").read_text(encoding="utf-8")
    assert '"insecure-registries"' in daemon_erb


def test_ros_buildfarm_config_lyrical_mode2_and_safety_policy() -> None:
    cfg_dir = REPO_ROOT / "submodules/ros_buildfarm_config"
    if not (cfg_dir / "index.yaml").is_file():
        pytest.skip("ros_buildfarm_config submodule not populated in worktree")
    index_data = yaml.safe_load((cfg_dir / "index.yaml").read_text(encoding="utf-8"))
    release_data = yaml.safe_load(
        (cfg_dir / "lyrical/release-build.yaml").read_text(encoding="utf-8")
    )
    SafetyPolicy.validate_buildfarm_configs(index_data, release_data)

    expected_repos = ["http://repo/ubuntu/building", "http://repo.ros2.org/ubuntu/building"]
    assert index_data["jenkins_url"] == "http://jenkins:8080"
    assert index_data["status_page_repositories"]["default"] == [
        "http://repo/ubuntu/building",
        "http://repo/ubuntu/testing",
        "http://repo/ubuntu/main",
    ]
    assert index_data["prerequisites"]["debian_repositories"] == expected_repos
    assert (
        index_data["prerequisites"]["debian_repository_keys"][0] == "__LOCAL_REPO_GPG_PUBLIC_KEY__"
    )
    assert len(index_data["prerequisites"]["debian_repository_keys"]) == 2

    assert release_data["target_repository"] == "http://repo/ubuntu/building"
    assert release_data["repositories"]["urls"] == expected_repos
    assert release_data["repositories"]["keys"][0] == "__LOCAL_REPO_GPG_PUBLIC_KEY__"
    assert len(release_data["repositories"]["keys"]) == 2
    assert "package_whitelist" not in release_data
    assert tuple(release_data["slice_packages"]) == TIER_1A_PACKAGES
    assert release_data["sync"] == {"package_count": 13, "packages": ["rclcpp"]}
    assert release_data["ros_buildfarm_repository_url"] == "git://repo/ros_buildfarm.git"
    assert release_data["ros_buildfarm_repository_version"] == (
        EXPECTED_BRANCHES["ros_buildfarm_config"]
    )
    assert release_data["pipeline_jobs"] is False
    assert release_data["orchestration_mode"] == "reverse-trigger"
    assert release_data["docker_mode"] == "baseline"
