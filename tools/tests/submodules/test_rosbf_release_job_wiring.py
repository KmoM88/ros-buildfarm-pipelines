"""Contract tests for ros_buildfarm release_job.py slice_packages, induced waves, and repo overrides."""

import sys
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
from catkin_pkg.package import parse_package_string

from buildfarm_tools.core.models import DockerMode, OrchestrationMode

REPO_ROOT = Path(__file__).resolve().parents[3]
ROSBF_DIR = REPO_ROOT / "submodules/ros_buildfarm"


def _load_modules():
    if not (ROSBF_DIR / "setup.py").is_file():
        pytest.skip("ros_buildfarm submodule not populated in worktree")
    if str(ROSBF_DIR) not in sys.path:
        sys.path.insert(0, str(ROSBF_DIR))
    from ros_buildfarm import release_job, trigger_job
    from ros_buildfarm.config.release_build_file import ReleaseBuildFile
    from ros_buildfarm.scripts.release import generate_release_maintenance_jobs as maint

    return release_job, trigger_job, ReleaseBuildFile, maint


def _pkg(name: str, deps: tuple[str, ...] = ()):
    tags = "".join(f"<depend>{d}</depend>" for d in deps)
    return parse_package_string(
        f'<package format="3"><name>{name}</name><version>1.0.0</version>'
        f'<description>d</description><maintainer email="m@example.org">m</maintainer>'
        f"<license>Apache-2.0</license>{tags}</package>"
    )


def test_release_job_slice_packages_waves_and_maintenance_repo_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    release_job, trigger_job, release_build_cls, maint = _load_modules()
    bf = release_build_cls(
        "default",
        {
            "type": "release-build",
            "version": 2,
            "targets": {"ubuntu": {"resolute": {"amd64": None}}},
            "target_repository": "http://repo/ubuntu/building",
            "upload_credential_id": "jenkins-agent",
            "abi_incompatibility_assumed": True,
            "skip_ignored_packages": True,
            "pipeline_jobs": True,
            "orchestration_mode": OrchestrationMode.WAVE_ORCHESTRATOR.value,
            "docker_mode": DockerMode.SHARED_GENERATOR_AND_BASE.value,
            "docker_base_image_override": "registry:5000/ros-buildfarm/binarydeb-base-lyrical-amd64",
            "prebaked_base_image": True,
            "ros_buildfarm_repository_url": "git://repo/ros_buildfarm.git",
            "ros_buildfarm_repository_version": "rossif/lyrical-pipelines-iter1",
            "slice_packages": ["ament_package", "rcutils", "rclcpp"],
            "repositories": {
                "urls": ["http://repo/ubuntu/building"],
                "keys": ["LOCALKEY"],
            },
        },
    )
    cfg = SimpleNamespace(
        jenkins_url="http://jenkins:8080",
        rosdistro_index_url="http://repo/rosdistro/index-v4.yaml",
        git_ssh_credential_id=None,
        notify_emails=[],
        prerequisites={
            "debian_repositories": ["http://repo/ubuntu/building"],
            "debian_repository_keys": ["LOCALKEY"],
        },
        distributions={"lyrical": {}},
    )
    pkgs = {
        "ament_package": _pkg("ament_package"),
        "ext_mid": _pkg("ext_mid", ("ament_package",)),
        "rcutils": _pkg("rcutils", ("ext_mid",)),
        "rclcpp": _pkg("rclcpp", ("rcutils",)),
    }
    rel_repo = SimpleNamespace(
        version="1.0.0-1",
        url="https://github.com/ros2/rcutils.git",
        package_names=list(pkgs),
    )
    dist = SimpleNamespace(
        release_packages={n: SimpleNamespace(repository_name="r") for n in pkgs},
        repositories={"r": SimpleNamespace(release_repository=rel_repo)},
    )
    monkeypatch.setattr(release_job, "get_config_index", lambda _u: cfg)
    monkeypatch.setattr(release_job, "get_release_build_files", lambda _c, _d: {"default": bf})
    monkeypatch.setattr(
        release_job,
        "get_index",
        lambda _u: SimpleNamespace(distributions={"lyrical": {"distribution_type": "ros2"}}),
    )
    monkeypatch.setattr(release_job, "get_distribution_file", lambda *_a: dist)
    monkeypatch.setattr(release_job, "_get_and_parse_distribution_cache", lambda *_a, **_kw: pkgs)
    monkeypatch.setattr(
        release_job, "configure_release_views", lambda *_a, **_kw: {"Lsrc_uR": "<v/>"}
    )

    groovy_path = tmp_path / "reconfigure_jobs.groovy"
    release_job.configure_release_jobs(
        "http://repo/index.yaml", "lyrical", "default", groovy_script=str(groovy_path)
    )
    jobs = {
        p.name.split(" ", 1)[1]: p.read_text("utf-8") for p in (tmp_path / "job_configs").iterdir()
    }
    assert "Lbin_uR64__ext_mid__ubuntu_resolute_amd64__binary" not in jobs
    rcutils_root = ElementTree.fromstring(jobs["Lbin_uR64__rcutils__ubuntu_resolute_amd64__binary"])
    assert rcutils_root.find("./disabled").text == "false"  # type: ignore[union-attr]
    assert rcutils_root.find(".//jenkins.triggers.ReverseBuildTrigger") is None
    assert "Lrel_prepare-base-images" in jobs and "Lrel_pipeline-trigger-wave" in jobs

    args = SimpleNamespace(
        config_url="http://repo/index.yaml",
        rosdistro_name="lyrical",
        release_build_name="default",
    )
    assert "git://repo/ros_buildfarm.git" in maint.get_trigger_jobs_job_config(args, cfg, bf)
    _ = trigger_job
