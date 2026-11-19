"""Contract tests for Option A <flow-definition> EmPy templates in KmoM88/ros_buildfarm."""

import sys
from collections import namedtuple
from pathlib import Path
from xml.etree import ElementTree

import pytest

from buildfarm_tools.core.models import DockerMode, OrchestrationMode

REPO_ROOT = Path(__file__).resolve().parents[3]
ROSBF_DIR = REPO_ROOT / "submodules/ros_buildfarm"
Repository = namedtuple("Repository", "url version")


def _load_templates():
    if not (ROSBF_DIR / "setup.py").is_file():
        pytest.skip("ros_buildfarm submodule not populated in worktree")
    if str(ROSBF_DIR) not in sys.path:
        sys.path.insert(0, str(ROSBF_DIR))
    from ros_buildfarm import templates

    return templates


def _job_context(**overrides):
    ctx = {
        "github_url": "https://github.com/ros2/rcutils/",
        "job_priority": 20,
        "node_label": "buildagent",
        "disabled": False,
        "ros_buildfarm_repository": Repository(
            "git://repo/ros_buildfarm.git", "rossif/lyrical-pipelines-iter1"
        ),
        "repository_urls": [
            "http://repo/ubuntu/building",
            "http://repo.ros2.org/ubuntu/building",
        ],
        "repository_keys": ["-----BEGIN PGP PUBLIC KEY BLOCK-----\nLOCAL\n-----END-----", "OSRF"],
        "target_repository": "http://repo/ubuntu/building",
        "rosdistro_index_url": "http://repo/rosdistro/index-v4.yaml",
        "rosdistro_name": "lyrical",
        "release_build_name": "default",
        "pkg_name": "rcutils",
        "debian_package_name": "ros-lyrical-rcutils",
        "os_name": "ubuntu",
        "os_code_name": "resolute",
        "arch": "amd64",
        "import_package_job_name": "Lrel_import-package",
        "credential_id": "jenkins-agent",
        "upload_host": "repo",
        "git_ssh_credential_id": None,
        "timeout_minutes": 90,
        "pipeline_shared_library": "ros-buildfarm-pipelines@main",
        "docker_mode": DockerMode.SHARED_GENERATOR_AND_BASE.value,
        "docker_base_image_override": "registry:5000/ros-buildfarm/binarydeb-base-lyrical-amd64",
        "prebaked_base_image": True,
        "orchestration_mode": OrchestrationMode.REVERSE_TRIGGER.value,
        "upstream_projects": [
            "Lsrc_uR__rcutils__ubuntu_resolute__source",
            "Lbin_uR64__ament_cmake__ubuntu_resolute_amd64__binary",
        ],
        "child_projects": ["Lrel_sync-packages-to-testing_resolute_amd64"],
        "shared_ccache": True,
        "build_environment_variables": ["MAKEFLAGS=-j2"],
        "skip_tests": True,
        "skip_rosdep_keys": [],
        "append_timestamp": True,
    }
    return ctx | overrides


def test_source_and_utility_pipeline_templates_render_valid_xml() -> None:
    templates = _load_templates()
    src_xml = templates.expand_template("release/deb/sourcepkg_pipeline_job.xml.em", _job_context())
    src_root = ElementTree.fromstring(src_xml)
    assert src_root.tag == "flow-definition"
    assert src_root.find(".//hint").text == "SURVIVABLE_NONATOMIC"  # type: ignore[union-attr]
    assert src_root.find(".//numToKeep").text == "10"  # type: ignore[union-attr]
    src_script = src_root.find("./definition/script").text or ""  # type: ignore[union-attr]
    assert (
        "rosReleaseSourceDeb([" in src_script
        and "debianPkgName: 'ros-lyrical-rcutils'" in src_script
    )

    for entrypoint, extra in (
        ("rosPrepareBaseImages", {"taskGeneratorImage": "registry:5000/ros-buildfarm/tg:resolute"}),
        (
            "rosReleaseWaveOrchestrator",
            {"sourceJobs": [], "binaryWaves": [], "syncJobName": "sync"},
        ),
    ):
        util_xml = templates.expand_template(
            "release/pipeline_utility_job.xml.em",
            {
                "job_priority": 30,
                "pipeline_shared_library": "ros-buildfarm-pipelines@main",
                "entrypoint_name": entrypoint,
                "entrypoint_config": extra,
            },
        )
        util_root = ElementTree.fromstring(util_xml)
        assert entrypoint in (util_root.find("./definition/script").text or "")  # type: ignore[union-attr]


def test_binary_pipeline_template_enforces_orchestration_mutual_exclusion() -> None:
    templates = _load_templates()
    rev_root = ElementTree.fromstring(
        templates.expand_template(
            "release/deb/binarypkg_pipeline_job.xml.em",
            _job_context(orchestration_mode=OrchestrationMode.REVERSE_TRIGGER.value),
        )
    )
    assert rev_root.find(".//jenkins.triggers.ReverseBuildTrigger") is not None
    assert "triggerSyncOnComplete: true" in (rev_root.find("./definition/script").text or "")  # type: ignore[union-attr]

    wave_root = ElementTree.fromstring(
        templates.expand_template(
            "release/deb/binarypkg_pipeline_job.xml.em",
            _job_context(orchestration_mode=OrchestrationMode.WAVE_ORCHESTRATOR.value),
        )
    )
    assert wave_root.find(".//jenkins.triggers.ReverseBuildTrigger") is None
    assert "triggerSyncOnComplete: false" in (wave_root.find("./definition/script").text or "")  # type: ignore[union-attr]
