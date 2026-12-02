"""Contract tests for KmoM88/ros_buildfarm pipeline schema, repo overrides, and hooks."""

import ast
import sys
from pathlib import Path

import pytest

from buildfarm_tools.core.models import TIER_1A_PACKAGES, DockerMode, OrchestrationMode

REPO_ROOT = Path(__file__).resolve().parents[3]
ROSBF_DIR = REPO_ROOT / "submodules/ros_buildfarm"


def _load_ros_buildfarm():
    if not (ROSBF_DIR / "setup.py").is_file():
        pytest.skip("ros_buildfarm submodule not populated in worktree")
    if str(ROSBF_DIR) not in sys.path:
        sys.path.insert(0, str(ROSBF_DIR))
    import ros_buildfarm
    from ros_buildfarm import git, templates
    from ros_buildfarm.config.release_build_file import VALID_DOCKER_MODES, ReleaseBuildFile
    from ros_buildfarm.wrapper import apt

    return ros_buildfarm, git, templates, ReleaseBuildFile, VALID_DOCKER_MODES, apt


def test_rosbf_pep440_version_and_repo_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    ros_buildfarm, git, _, _, _, apt = _load_ros_buildfarm()
    assert ros_buildfarm.__version__ == "4.1.1+rossif.lyrical.pipelines.iter2"
    assert "/" not in ros_buildfarm.__version__
    assert git.FALLBACK_REPOSITORY_VERSION == "rossif/lyrical-pipelines-iter2"
    monkeypatch.setenv("ROS_BUILDFARM_REPOSITORY_URL", "git://repo/ros_buildfarm.git")
    monkeypatch.setenv("ROS_BUILDFARM_REPOSITORY_VERSION", "rossif/lyrical-pipelines-iter2")
    assert git.get_repository() == (
        "git://repo/ros_buildfarm.git",
        "rossif/lyrical-pipelines-iter2",
    )
    with pytest.raises(ValueError, match="not implemented"):
        apt.main(["bogus-subcommand"])


def test_rosbf_release_build_file_matches_core_enums_without_asserts() -> None:
    _, _, _, release_build_cls, valid_docker_modes, _ = _load_ros_buildfarm()
    src = (ROSBF_DIR / "ros_buildfarm/config/release_build_file.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    helper_asserts = [
        n
        for fn in tree.body
        if isinstance(fn, ast.FunctionDef)
        for n in ast.walk(fn)
        if isinstance(n, ast.Assert)
    ]
    assert helper_asserts == []
    assert valid_docker_modes == (
        "baseline",
        "shared-generator",
        "shared-generator-and-base",
        "buildkit-apt-cache",
        "ephemeral-run",
        "ament-base",
    )
    assert {d.value for d in DockerMode} <= set(valid_docker_modes)

    for orch in OrchestrationMode:
        for dmode in valid_docker_modes:
            bf = release_build_cls(
                "default",
                {
                    "type": "release-build",
                    "version": 2,
                    "targets": {"ubuntu": {"resolute": {"amd64": None}}},
                    "target_repository": "http://repo/ubuntu/building",
                    "upload_credential_id": "jenkins-agent",
                    "pipeline_jobs": True,
                    "orchestration_mode": orch.value,
                    "docker_mode": dmode,
                    "docker_base_image_override": (
                        "registry:5000/ros-buildfarm/binarydeb-base-lyrical-amd64"
                    ),
                    "prebaked_base_image": True,
                    "slice_packages": list(TIER_1A_PACKAGES),
                },
            )
            assert (bf.orchestration_mode, bf.docker_mode) == (orch.value, dmode)
            assert bf.slice_packages == list(TIER_1A_PACKAGES)


def test_rosbf_groovy_reconfigure_upstream_and_noble_dockerfile_hooks() -> None:
    _, _, templates, _, _, _ = _load_ros_buildfarm()
    reconf = templates.expand_template(
        "snippet/reconfigure_jobs.groovy.em",
        {"job_prefixes_and_names": {}, "dry_run": False, "expected_num_jobs": 1},
    )
    assert "get_root_tag" in reconf and "p.delete()" in reconf and "createProjectFromXML" in reconf

    trig = templates.expand_template(
        "release/trigger_jobs.groovy.em", {"not_failed_only": False, "job_names": []}
    )
    assert "ParameterizedJobMixIn.getTrigger" in trig and "ReverseBuildTrigger.class" in trig

    broken_xml = templates.expand_template(
        "release/release_trigger-broken-with-non-broken-upstream_job.xml.em",
        {
            "template_name": "broken",
            "recipients": [],
            "source_project_name_prefix": "Lsrc",
            "binary_project_name_prefix": "Lbin",
        },
    )
    assert "get_upstream_projects(p)" in broken_xml and "getAllItems(Job)" in broken_xml

    trig_snippet = templates.expand_template(
        "snippet/trigger-jobs_job.xml.em",
        {
            "template_name": "trig",
            "has_force_parameter": True,
            "project_name_pattern": "L.*",
            "recipients": [],
        },
    )
    assert (
        "getAllItems(Job)" in trig_snippet
        and "ParameterizedJobMixIn.scheduleBuild2" in trig_snippet
    )

    for tpl in (
        "release/release_create_reconfigure_task.Dockerfile.em",
        "release/release_create_trigger_task.Dockerfile.em",
    ):
        df = templates.expand_template(
            tpl,
            {
                "template_name": tpl,
                "timezone": "UTC",
                "uid": 1001,
                "distribution_repository_keys": [],
                "distribution_repository_urls": [],
                "wrapper_scripts": {},
                "config_url": "http://repo/index.yaml",
                "rosdistro_name": "lyrical",
                "source_build_name": "default",
                "release_build_name": "default",
                "groovy_script": "/tmp/g",
                "dry_run": False,
                "package_names": [],
                "cache_dir": "/tmp/c",
                "missing_only": True,
                "source_only": False,
                "not_failed_only": False,
            },
        )
        assert "FROM ubuntu:noble" in df and "focal" not in df
