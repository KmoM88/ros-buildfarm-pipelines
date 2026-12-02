"""Subprocess-isolated contract tests for testfarm ros_buildfarm Option 1A schema and naming."""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
TESTFARM_ROSBF_DIR = REPO_ROOT / "submodules/testfarm/ros_buildfarm"
TESTFARM_CFG_DIR = REPO_ROOT / "submodules/testfarm/ros_buildfarm_config"
EXPECTED_BRANCH = "testfarm/lyrical-option1a-pipeline-orchestrator"


def _run_isolated(code: str, extra_env: dict[str, str] | None = None) -> None:
    if not (TESTFARM_ROSBF_DIR / "setup.py").is_file():
        pytest.skip("testfarm/ros_buildfarm submodule not populated in worktree")
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("ROS_BUILDFARM_") and k != "GIT_BRANCH"
    }
    env["PYTHONPATH"] = str(TESTFARM_ROSBF_DIR)
    if extra_env:
        env.update(extra_env)
    before = {m for m in sys.modules if m == "ros_buildfarm" or m.startswith("ros_buildfarm.")}
    proc = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    after = {m for m in sys.modules if m == "ros_buildfarm" or m.startswith("ros_buildfarm.")}
    assert after == before
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_testfarm_rosbf_ancestry_version_cleanliness_and_git_overrides() -> None:
    _run_isolated(
        f"""
        import ast, subprocess
        from pathlib import Path
        from types import SimpleNamespace
        import ros_buildfarm
        from ros_buildfarm import git
        root = Path({str(TESTFARM_ROSBF_DIR)!r})
        assert subprocess.run(['git', '-C', str(root), 'merge-base', '--is-ancestor', '1d47309', 'HEAD']).returncode == 0
        assert "'version': '4.1.1+testfarm.option1a'" in (root / 'setup.py').read_text()
        rbf_src = (root / 'ros_buildfarm/config/release_build_file.py').read_text()
        assert all(t not in rbf_src for t in ('docker_base_image_override', 'prebaked_base_image', 'registry:5000', 'ament-base'))
        assert [n for f in ast.parse(rbf_src).body if isinstance(f, ast.FunctionDef) for n in ast.walk(f) if isinstance(n, ast.Assert)] == []
        assert ros_buildfarm.__version__ == '4.1.1+testfarm.option1a' and '/' not in ros_buildfarm.__version__
        assert git.get_repository() == ('https://github.com/KmoM88/ros_buildfarm.git', {EXPECTED_BRANCH!r})
        bf = SimpleNamespace(ros_buildfarm_repository_url='https://x.org/r.git', ros_buildfarm_repository_version='b1')
        assert git.get_repository(bf) == ('https://x.org/r.git', 'b1')
        """
    )
    _run_isolated(
        "from ros_buildfarm import git; assert git.get_repository() == ('https://x.org/e.git', 'b2')",
        extra_env={
            "ROS_BUILDFARM_REPOSITORY_URL": "https://x.org/e.git",
            "ROS_BUILDFARM_REPOSITORY_VERSION": "b2",
        },
    )


def test_testfarm_rosbf_release_build_file_schema_and_real_configs() -> None:
    if not (TESTFARM_CFG_DIR / "index.yaml").is_file():
        pytest.skip("testfarm/ros_buildfarm_config submodule not populated in worktree")
    _run_isolated(
        f"""
        from pathlib import Path
        import yaml
        from ros_buildfarm.config.release_build_file import VALID_DOCKER_MODES, ReleaseBuildFile
        assert VALID_DOCKER_MODES == ('baseline',)
        cfg = Path({str(TESTFARM_CFG_DIR)!r})
        fs = ReleaseBuildFile('poc_fs', yaml.safe_load((cfg / 'lyrical/release-poc-fs.yaml').read_text()))
        pipe = ReleaseBuildFile('poc_pipe', yaml.safe_load((cfg / 'lyrical/release-poc-pipe.yaml').read_text()))
        assert (fs.isolate_by_build_name, fs.disable_cron_triggers, fs.job_type, fs.pipeline_jobs) == (True, True, 'freestyle', False)
        assert (fs.orchestration_mode, fs.docker_mode, fs.upload_mode, fs.ssh_config_name) == ('reverse-trigger', 'baseline', 'publish-over-ssh', 'repo')
        assert (pipe.job_type, pipe.pipeline_jobs, pipe.orchestration_mode, pipe.docker_mode) == ('pipeline', True, 'wave-orchestrator', 'baseline')
        assert (pipe.upload_mode, pipe.ssh_config_name, pipe.pipeline_shared_library) == ('publish-over-ssh', 'repo', 'ros-buildfarm-pipelines@main')
        assert len(fs.slice_packages) == 13 and fs.slice_packages == pipe.slice_packages
        base = {{'type': 'release-build', 'version': 2, 'targets': {{'ubuntu': {{'resolute': {{'amd64': None}}}}}},
                 'target_repository': 'http://repo.test.ros2.org/ubuntu/building', 'upload_credential_id': 'jenkins-agent'}}
        assert ReleaseBuildFile('d', base).orchestration_mode == 'reverse-trigger'
        p1 = ReleaseBuildFile('p1', base | {{'job_type': 'pipeline', 'isolate_by_build_name': True}})
        assert (p1.pipeline_jobs, p1.orchestration_mode, p1.disable_cron_triggers) == (True, 'wave-orchestrator', True)
        assert ReleaseBuildFile('p2', base | {{'pipeline_jobs': True}}).job_type == 'pipeline'
        for bad in ({{'docker_mode': 'ament-base'}}, {{'docker_mode': 'ephemeral-run'}}, {{'docker_mode': 'buildkit-apt-cache'}},
                    {{'job_type': 'pipeline', 'orchestration_mode': 'reverse-trigger'}},
                    {{'job_type': 'freestyle', 'orchestration_mode': 'wave-orchestrator'}},
                    {{'job_type': 'pipeline', 'pipeline_jobs': False}}, {{'upload_mode': 's3'}}, {{'slice_packages': []}}):
            try:
                ReleaseBuildFile('bad', base | bad)
                raise AssertionError(f'Expected ValueError for {{bad!r}}')
            except ValueError:
                pass
        """
    )


def test_testfarm_rosbf_isolated_naming_and_groovy_literals() -> None:
    _run_isolated(
        """
        from types import SimpleNamespace
        from ros_buildfarm import common, templates
        assert (common.get_release_source_view_prefix('lyrical'), common.get_release_source_view_prefix('lyrical', 'poc_fs')) == ('Lsrc', 'Lsrc_poc_fs')
        assert (common.get_release_source_view_name('lyrical', 'ubuntu', 'resolute'),
                common.get_release_source_view_name('lyrical', 'ubuntu', 'resolute', 'poc_pipe')) == ('Lsrc_uR', 'Lsrc_poc_pipe_uR')
        assert common.get_release_view_name('lyrical', 'poc_fs', 'ubuntu', 'resolute', 'source') == 'Lsrc_uR'
        assert common.get_release_view_name('lyrical', 'poc_fs', 'ubuntu', 'resolute', 'source', isolate_by_build_name=True) == 'Lsrc_poc_fs_uR'
        assert common.get_sourcedeb_job_name('lyrical', 'poc_fs', 'rcutils', 'ubuntu', 'resolute') == 'Lsrc_uR__rcutils__ubuntu_resolute__source'
        assert common.get_sourcedeb_job_name('lyrical', 'poc_fs', 'rcutils', 'ubuntu', 'resolute', isolate_by_build_name=True) == 'Lsrc_poc_fs_uR__rcutils__ubuntu_resolute__source'
        tgt = {'ubuntu': {'resolute': {'amd64': None}}}
        u_iso = common.get_release_job_urls('https://build.test.ros2.org', {'poc_fs': SimpleNamespace(targets=tgt, isolate_by_build_name=True), 'poc_pipe': SimpleNamespace(targets=tgt, isolate_by_build_name=True)}, 'lyrical', 'rcutils')
        assert u_iso[:2] == ['https://build.test.ros2.org/view/Lsrc_poc_fs_uR/job/Lsrc_poc_fs_uR__rcutils__ubuntu_resolute__source', 'https://build.test.ros2.org/view/Lsrc_poc_pipe_uR/job/Lsrc_poc_pipe_uR__rcutils__ubuntu_resolute__source'] and len(u_iso) == 4
        u_stk = common.get_release_job_urls('https://build.test.ros2.org', {'poc_fs': SimpleNamespace(targets=tgt), 'poc_pipe': SimpleNamespace(targets=tgt)}, 'lyrical', 'rcutils')
        assert u_stk[0] == 'https://build.test.ros2.org/view/Lsrc_uR/job/Lsrc_uR__rcutils__ubuntu_resolute__source' and len(u_stk) == 3
        ctx = {}; templates._add_helper_functions(ctx); g = ctx['GROOVY']
        assert (g(None), g(True), g(False), g(7), g({}), g([1, 'x'])) == ('null', 'true', 'false', '7', '[:]', "[1, 'x']")
        assert g("a\\\\b'c\\r\\n") == "'a\\\\\\\\b\\\\'c\\\\r\\\\n'" and g({'pkg': 'rcutils', 'a-b': True}) == "[\\n  pkg: 'rcutils',\\n  'a-b': true\\n]"
        """
    )
