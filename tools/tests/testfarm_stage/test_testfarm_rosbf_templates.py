"""Subprocess-isolated contract tests for Option 1A templates in testfarm ros_buildfarm."""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
TESTFARM_ROSBF_DIR = REPO_ROOT / "submodules/testfarm/ros_buildfarm"
TPL_DIR = TESTFARM_ROSBF_DIR / "ros_buildfarm/templates/release"


def _run_isolated(code: str) -> None:
    if not (TPL_DIR / "pipeline_utility_job.xml.em").is_file():
        pytest.skip("Option 1A templates not populated in testfarm/ros_buildfarm")
    env = {k: v for k, v in os.environ.items() if not k.startswith("ROS_BUILDFARM_")}
    env["PYTHONPATH"] = str(TESTFARM_ROSBF_DIR)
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
    assert after == before and proc.returncode == 0, (
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )


def test_option1a_pipeline_and_clean_slice_templates(tmp_path: Path) -> None:
    _run_isolated(
        f"""
        import subprocess, xml.etree.ElementTree as ET
        from pathlib import Path
        from types import SimpleNamespace
        from ros_buildfarm.templates import expand_template
        tpl_dir = Path({str(TPL_DIR)!r})
        for rel in ('pipeline_utility_job.xml.em', 'deb/sourcepkg_pipeline_job.xml.em', 'deb/binarypkg_pipeline_job.xml.em'):
            assert all(b not in (tpl_dir / rel).read_text() for b in ('ReverseBuildTrigger', 'dockerBaseImageOverride', 'prebakedBaseImage', 'registry:5000'))
        u_xml = expand_template('release/pipeline_utility_job.xml.em', {{'job_priority': 35, 'disabled': True, 'pipeline_shared_library': 'ros-buildfarm-pipelines@main', 'entrypoint_name': 'rosReleaseWaveOrchestrator', 'entrypoint_config': {{'note': 'a<b>&c'}}, 'parameters': [{{'type': 'string', 'name': 'initial_completed_jobs', 'description': 'done'}}]}})
        u = ET.fromstring(u_xml)
        assert u.tag == 'flow-definition' and u.findtext('disabled') == 'true' and 'ReverseBuildTrigger' not in u_xml
        assert (u.findtext('.//daysToKeep'), u.findtext('.//numToKeep'), u.findtext('.//artifactNumToKeep')) == ('730', '10', '2')
        assert u.find('.//org.jenkinsci.plugins.workflow.job.properties.DisableConcurrentBuildsJobProperty') is not None
        assert u.findtext('.//hint') == 'SURVIVABLE_NONATOMIC' and u.findtext('./definition/sandbox') == 'true' and "note: 'a<b>&c'" in (u.findtext('./definition/script') or '')
        common = {{'github_url': 'https://github.com/ros2-gbp/rcutils-release', 'job_priority': 30, 'node_label': 'buildagent', 'disabled': False, 'ros_buildfarm_repository': SimpleNamespace(url='https://github.com/KmoM88/ros_buildfarm.git', version='main'), 'rosdistro_index_url': 'https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml', 'rosdistro_name': 'lyrical', 'release_build_name': 'poc_pipe', 'pkg_name': 'rcutils', 'debian_package_name': 'ros-lyrical-rcutils', 'os_name': 'ubuntu', 'os_code_name': 'resolute', 'arch': 'amd64', 'repository_urls': ['http://repo.test.ros2.org/ubuntu/building'], 'repository_keys': ['KEY1'], 'import_package_job_name': 'Lrel_poc_pipe_import-package', 'upload_mode': 'publish-over-ssh', 'ssh_config_name': 'repo', 'credential_id': None, 'timeout_minutes': 90, 'pipeline_shared_library': 'ros-buildfarm-pipelines@main'}}
        s_xml = expand_template('release/deb/sourcepkg_pipeline_job.xml.em', common | {{'sourcedeb_files': ['sourcedeb/*.dsc']}})
        b_xml = expand_template('release/deb/binarypkg_pipeline_job.xml.em', common | {{'target_repository': 'http://repo.test.ros2.org/ubuntu/building', 'binarydeb_files': ['binarydeb/*.deb'], 'child_projects': ['Lrel_poc_pipe_sync-packages-to-testing_resolute_amd64'], 'shared_ccache': True, 'build_environment_variables': ['A=1'], 'skip_tests': True, 'skip_rosdep_keys': [], 'append_timestamp': True}})
        for xml, ep in ((s_xml, 'rosReleaseSourceDeb'), (b_xml, 'rosReleaseBinaryDeb')):
            r = ET.fromstring(xml); sc = r.findtext('./definition/script') or ''
            assert r.tag == 'flow-definition' and r.findtext('.//hudson.model.BooleanParameterDefinition/name') == 'skip_cleanup'
            assert all(t in sc for t in (ep, "uploadMode: 'publish-over-ssh'", "sshConfigName: 'repo'", "dockerMode: 'baseline'"))
            assert all(b not in xml for b in ('ReverseBuildTrigger', 'dockerBaseImageOverride', 'prebakedBaseImage'))
        assert "sourcedebFiles: ['sourcedeb/*.dsc']" in s_xml and all(t in b_xml for t in ("binarydebFiles: ['binarydeb/*.deb']", "orchestrationMode: 'wave-orchestrator'", 'triggerSyncOnComplete: false'))
        c_raw = (tpl_dir / 'deb/clean_slice_packages_job.xml.em').read_text()
        c_xml = expand_template('release/deb/clean_slice_packages_job.xml.em', {{'os_code_name': 'resolute', 'debian_pkg_names': ['ros-lyrical-ament-package', 'ros-lyrical-rclcpp']}})
        c_root = ET.fromstring(c_xml); cmd = c_root.findtext('.//hudson.tasks.Shell/command') or ''
        assert c_root.tag == 'project' and c_root.findtext('assignedNode') == 'building_repository' and c_root.findtext('concurrentBuild') == 'false'
        assert all(b not in c_raw and b not in c_xml for b in ('clearvanished', 'deleteunreferenced', 'TimerTrigger', 'Mailer', 'recipients'))
        assert all(t in cmd for t in ('# BEGIN SECTION: Clean slice packages from building and testing', '--waitforlock 60 removesrcs', '/home/jenkins-agent/.buildfarm/reprepro-updater.ini'))
        tmp = Path({str(tmp_path)!r}); bld, tst, bin_dir, log = tmp / 'building', tmp / 'testing', tmp / 'bin', tmp / 'calls.log'
        for d in (bld / 'queue/resolute/Lsrc_poc_pipe_x', bld / 'queue/resolute/Lbin_poc_fs_y', bld / 'queue/resolute/Lrel_poc_z', bld / 'queue/resolute/Rbin_uR64_keep', tst, bin_dir):
            d.mkdir(parents=True)
        (tmp / 'r.ini').write_text(f'[ubuntu_building]\\nrepository_path: {{bld}}\\n[ubuntu_testing]\\nrepository_path: {{tst}}\\n')
        shim = bin_dir / 'reprepro'
        shim.write_text(f'#!/bin/sh\\necho "$*" >> {{log}}\\nif [ "$FAIL_LOCK" = "1" ]; then echo "Error: lock" >&2; exit 2; fi\\nif [ "$MIXED_ERR" = "1" ]; then echo "Not removed as not found: x" >&2; echo "ERROR: gpg signing failed" >&2; exit 255; fi\\nif echo "$*" | grep -q "{{tst}}"; then echo "Not removed as not found: x" >&2; exit 254; fi\\n')
        shim.chmod(0o755)
        env = {{'PATH': f'{{bin_dir}}:/usr/bin:/bin', 'REPREPRO_UPDATER_INI': str(tmp / 'r.ini')}}
        subprocess.run(['bash', '-c', cmd], env=env, check=True)
        assert log.read_text().splitlines() == [f'-b {{r}} --waitforlock 60 removesrcs resolute ros-lyrical-ament-package ros-lyrical-rclcpp' for r in (bld, tst)]
        assert sorted(p.name for p in (bld / 'queue/resolute').iterdir()) == ['Rbin_uR64_keep']
        assert subprocess.run(['bash', '-c', cmd], env=env | {{'FAIL_LOCK': '1'}}).returncode == 2
        assert subprocess.run(['bash', '-c', cmd], env=env | {{'MIXED_ERR': '1'}}).returncode == 255
        """
    )


def test_maintenance_cron_suppression_and_dockerfiles() -> None:
    _run_isolated(
        f"""
        import xml.etree.ElementTree as ET
        from pathlib import Path
        from types import SimpleNamespace
        from ros_buildfarm.templates import expand_template
        tpl_dir = Path({str(TPL_DIR)!r})
        m_base = {{'script_generating_key_files': [], 'config_url': 'https://example.org/index.yaml', 'rosdistro_name': 'lyrical', 'release_build_name': 'poc_fs', 'repository_args': [], 'credentials_src': '~/.buildfarm', 'credentials_dst': '/home/buildfarm/.buildfarm', 'ros_buildfarm_repository': SimpleNamespace(url='https://github.com/KmoM88/ros_buildfarm.git', version='main'), 'recipients': [], 'source_project_name_prefix': 'Lsrc_poc_fs', 'binary_project_name_prefix': 'Lbin_poc_fs', 'missed_jobs': False}}
        for tpl in ('release/release_trigger-jobs_job.xml.em', 'release/release_reconfigure-jobs_job.xml.em', 'release/release_trigger-broken-with-non-broken-upstream_job.xml.em'):
            off = expand_template(tpl, m_base | {{'disable_cron_triggers': True, 'disabled': True}})
            on = expand_template(tpl, m_base | {{'disable_cron_triggers': False}})
            assert ET.fromstring(off).tag == 'project' and 'TimerTrigger' not in off and 'TimerTrigger' in on
        assert ET.fromstring(expand_template('release/release_trigger-jobs_job.xml.em', m_base | {{'disabled': True, 'disable_cron_triggers': True}})).findtext('disabled') == 'true'
        assert ET.fromstring(expand_template('release/release_trigger-jobs_job.xml.em', m_base | {{'missed_jobs': True, 'disable_cron_triggers': True}})).findtext('disabled') == 'false'
        d_base = {{'uid': 1000, 'distribution_repository_keys': [], 'distribution_repository_urls': [], 'rosdistro_name': 'lyrical', 'release_build_name': 'poc_pipe', 'source_build_name': 'poc_pipe', 'config_url': 'https://example.org/index.yaml', 'os_name': 'ubuntu', 'os_code_name': 'resolute', 'arch': 'amd64', 'cache_dir': '/tmp/cache', 'return_zero': False, 'groovy_script': '/tmp/g.groovy', 'dry_run': False, 'package_names': [], 'missing_only': False, 'source_only': False, 'not_failed_only': False}}
        for f, expected in (('release_check_sync_criteria_task.Dockerfile.em', 'FROM ubuntu:resolute'), ('release_create_reconfigure_task.Dockerfile.em', 'FROM ubuntu:noble'), ('release_create_trigger_task.Dockerfile.em', 'FROM ubuntu:noble')):
            df = expand_template(f'release/{{f}}', d_base)
            assert 'focal' not in (tpl_dir / f).read_text() and 'focal' not in df and 'VOLUME ["/var/cache/apt/archives"]' in df and expected in df
            if 'noble' in expected:
                assert 'python3-setuptools' in df and 'pip3 install --break-system-packages jenkinsapi' in df
        """
    )
