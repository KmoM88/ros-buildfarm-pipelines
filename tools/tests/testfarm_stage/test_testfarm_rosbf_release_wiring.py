"""Subprocess-isolated 59-job + 6-view Option 1A wiring tests for testfarm ros_buildfarm."""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
TESTFARM_ROSBF_DIR = REPO_ROOT / "submodules/testfarm/ros_buildfarm"
TESTFARM_CFG_DIR = REPO_ROOT / "submodules/testfarm/ros_buildfarm_config"
CANONICAL_TESTFARM_CONFIG_URL = (
    "https://raw.githubusercontent.com/KmoM88/ros_buildfarm_config/"
    "testfarm/lyrical-option1a-pipeline-orchestrator/index.yaml"
)


def test_option1a_59_jobs_6_views_and_slice_isolation(tmp_path: Path) -> None:
    if not (TESTFARM_ROSBF_DIR / "setup.py").is_file():
        pytest.skip("testfarm/ros_buildfarm submodule not populated")
    env = {k: v for k, v in os.environ.items() if not k.startswith("ROS_BUILDFARM_")}
    env.pop("GIT_BRANCH", None)
    env["PYTHONPATH"] = str(TESTFARM_ROSBF_DIR)
    before = {m for m in sys.modules if m == "ros_buildfarm" or m.startswith("ros_buildfarm.")}
    code = f"""
        import json, re, xml.etree.ElementTree as ET
        from pathlib import Path
        from types import SimpleNamespace
        from catkin_pkg.package import parse_package_string
        import ros_buildfarm.config as rcfg, ros_buildfarm.config.loader as rloader
        from ros_buildfarm import common, release_job as rj, trigger_job as tj
        from ros_buildfarm.scripts.release import check_sync_criteria as csc, generate_release_maintenance_jobs as maint
        root, cfg_dir, tmp, cfg_url = Path({str(REPO_ROOT)!r}), Path({str(TESTFARM_CFG_DIR)!r}), Path({str(tmp_path)!r}), {CANONICAL_TESTFARM_CONFIG_URL!r}
        rloader.load_url = rcfg.load_url = lambda u, **_k: (cfg_dir / u[len(cfg_url.rsplit('/', 1)[0]) + 1:]).read_text('utf-8')
        assert (common.get_import_package_job_name('lyrical', 'deb'), common.get_import_package_job_name('lyrical', 'deb', 'poc_pipe'), common.get_sync_packages_to_testing_job_name('lyrical', 'ubuntu', 'resolute', 'amd64', 'poc_fs')) == ('Lrel_import-package', 'Lrel_poc_pipe_import-package', 'Lrel_poc_fs_sync-packages-to-testing_resolute_amd64')
        deps_map = {{'ament_package': (), 'ament_cmake_core': ('ament_package',), 'ament_cmake': ('ament_cmake_core',), 'ext_bridge': ('ament_package', 'ament_cmake'), 'rcutils': ('ext_bridge',), 'rmw_implementation_cmake': ('ament_cmake',), 'rosidl_typesupport_interface': ('ament_cmake',), 'rcpputils': ('rcutils',), 'rmw': ('rcutils', 'rosidl_typesupport_interface'), 'rcl_logging_interface': ('rcpputils',), 'rcl_yaml_param_parser': ('rmw',), 'rcl_logging_spdlog': ('rcl_logging_interface',), 'rcl': ('rcl_logging_spdlog', 'rcl_yaml_param_parser', 'rmw_implementation_cmake'), 'rclcpp': ('rcl',)}}
        pkgs = {{n: parse_package_string(f'<package format="3"><name>{{n}}</name><version>1.0.0</version><description>d</description><maintainer email="m@example.org">m</maintainer><license>Apache-2.0</license>' + ''.join(f'<depend>{{d}}</depend>' for d in ds) + '</package>') for n, ds in deps_map.items()}}
        dist = SimpleNamespace(release_packages={{n: SimpleNamespace(repository_name='r') for n in pkgs}}, repositories={{'r': SimpleNamespace(release_repository=SimpleNamespace(version='1.0.0-1', url='https://github.com/ros2-gbp/rcutils-release.git', package_names=list(pkgs)))}})
        rj.get_index = tj.get_index = csc.get_index = lambda _u: SimpleNamespace(distributions={{'lyrical': {{'distribution_type': 'ros2'}}}})
        rj.get_distribution_file = csc.get_distribution_file = tj.get_cached_distribution = lambda *_a: dist; rj._get_and_parse_distribution_cache = lambda *_a, **_k: pkgs
        cfg = rcfg.get_index(cfg_url); bfs = rcfg.get_release_build_files(cfg, 'lyrical'); jobs, views = {{}}, {{}}
        for b, expected_n in (('poc_fs', 28), ('poc_pipe', 29)):
            bd = tmp / b; bd.mkdir(); rj.configure_release_jobs(cfg_url, 'lyrical', b, groovy_script=str(bd / 'reconfigure.groovy'))
            b_jobs = {{p.name.split(' ', 1)[1]: p.read_text('utf-8') for p in (bd / 'job_configs').iterdir()}}; b_views = {{p.name: p.read_text('utf-8') for p in (bd / 'view_configs').iterdir()}}
            assert len(b_jobs) == expected_n and set(b_views) == {{f'Lsrc_{{b}}_uR', f'Lbin_{{b}}_uR64', f'Lrel_{{b}}'}} and f"'Lsrc_{{b}}_uR__'" in (bd / 'reconfigure.groovy').read_text('utf-8')
            assert set(jobs).isdisjoint(b_jobs) and set(views).isdisjoint(b_views); jobs.update(b_jobs); views.update(b_views)
        jobs['Lrel_poc_fs_trigger-jobs'] = maint.get_trigger_jobs_job_config(SimpleNamespace(config_url=cfg_url, rosdistro_name='lyrical', release_build_name='poc_fs', dry_run=False), cfg, bfs['poc_fs'])
        assert ET.fromstring(maint.get_trigger_jobs_job_config(SimpleNamespace(config_url=cfg_url, rosdistro_name='lyrical', release_build_name='poc_pipe', dry_run=False), cfg, bfs['poc_pipe'])).findtext('disabled') == 'true'
        cn, cx = rj.configure_clean_slice_packages_job('lyrical', 'resolute', bfs['poc_fs'].slice_packages); jobs[cn] = cx
        poc_views, live_views = set('Lsrc_poc_fs_uR Lbin_poc_fs_uR64 Lrel_poc_fs Lsrc_poc_pipe_uR Lbin_poc_pipe_uR64 Lrel_poc_pipe'.split()), set('Manage all Hbin_uJ64 Hsrc_uJ Jbin_uN64 Jsrc_uN Kbin_uN64 Ksrc_uN Rbin_uN64 Rbin_uR64 Rsrc_uN Rsrc_uR Cbin_uR64 Ebin_uR64'.split())
        if (root / 'artifacts/testfarm/inventory.json').is_file(): live_views |= set(json.loads((root / 'artifacts/testfarm/inventory.json').read_text('utf-8')).get('views', ())) - poc_views
        assert cn == 'Lrel_poc_clean-slice-packages' and len(jobs) == 59 and set(views) == poc_views and poc_views.isdisjoint(live_views)
        for jn, jx in jobs.items():
            ET.fromstring(jx); assert jn.startswith(('Lsrc_poc_fs_', 'Lbin_poc_fs_', 'Lrel_poc_fs_', 'Lsrc_poc_pipe_', 'Lbin_poc_pipe_', 'Lrel_poc_pipe_', 'Lrel_poc_clean')) and 'ext_bridge' not in jn
            assert all(tok not in jx for tok in ('prepare-base-images', 'sync-packages-to-main', 'file://', 'TimerTrigger', '<recipients>', '<recipientList>'))
            if '_poc_pipe_' in jn: assert 'ReverseBuildTrigger' not in jx and (not jn.startswith(('Lsrc_poc_pipe_', 'Lbin_poc_pipe_')) or all(t in jx for t in ("dockerMode: 'baseline'", "uploadMode: 'publish-over-ssh'", "sshConfigName: 'repo'", "importPackageJobName: 'Lrel_poc_pipe_import-package'")))
        for vx in views.values():
            rx = re.compile(ET.fromstring(vx).findtext('includeRegex') or '^$'); assert not any(rx.match(s) for s in ('Rsrc_uR__rcutils__ubuntu_resolute__source', 'Rbin_uR64__rcutils__ubuntu_resolute_amd64__binary', 'Rrel_trigger-jobs', 'import_upstream')) and any(rx.match(j) for j in jobs)
        assert all(t in jobs['Lrel_poc_pipe_pipeline-trigger-wave'] for t in ('rosReleaseWaveOrchestrator', "dockerMode: 'baseline'", "orchestrationMode: 'wave-orchestrator'", 'jobTimeoutMinutes: 180', 'timeoutMinutes: 360', "syncJobName: 'Lrel_poc_pipe_sync-packages-to-testing_resolute_amd64'", 'initial_completed_jobs', "['Lbin_poc_pipe_uR64__rcutils__ubuntu_resolute_amd64__binary', 'Lbin_poc_pipe_uR64__rmw_implementation_cmake__ubuntu_resolute_amd64__binary', 'Lbin_poc_pipe_uR64__rosidl_typesupport_interface__ubuntu_resolute_amd64__binary']"))
        fs_rc_up = ET.fromstring(jobs['Lbin_poc_fs_uR64__rcutils__ubuntu_resolute_amd64__binary']).findtext('.//jenkins.triggers.ReverseBuildTrigger/upstreamProjects') or ''
        assert 'Lbin_poc_fs_uR64__ament_package__ubuntu_resolute_amd64__binary' in fs_rc_up and 'ext_bridge' not in fs_rc_up and all(cfg_url in jobs[k] for k in ('Lrel_poc_fs_trigger-jobs', 'Lrel_poc_fs_sync-packages-to-testing_resolute_amd64', 'Lrel_poc_pipe_sync-packages-to-testing_resolute_amd64'))
        t, debs = common.Target('ubuntu', 'resolute', 'amd64'), {{common.get_os_package_name('lyrical', p): SimpleNamespace(version='1.0.0-1') for p in bfs['poc_fs'].slice_packages}}
        csc.get_package_repo_data = lambda _r, _t, _c: {{t: dict(list(debs.items())[:-1])}}; assert not csc.check_sync_criteria(cfg_url, 'lyrical', 'poc_fs', 'ubuntu', 'resolute', 'amd64', str(tmp))
        csc.get_package_repo_data = lambda _r, _t, _c: {{t: debs}}; assert csc.check_sync_criteria(cfg_url, 'lyrical', 'poc_fs', 'ubuntu', 'resolute', 'amd64', str(tmp)); bfs['poc_fs'].sync_package_percent = 1.0; csc.get_release_build_files = lambda *_a: bfs; assert csc.check_sync_criteria(cfg_url, 'lyrical', 'poc_fs', 'ubuntu', 'resolute', 'amd64', str(tmp))
        tg = tmp / 'trig.groovy'; tj.trigger_release_jobs(cfg_url, 'lyrical', 'poc_fs', False, True, str(tmp), groovy_script=str(tg)); assert tg.read_text('utf-8').count('Lsrc_poc_fs_uR__') == 13 and 'ext_bridge' not in tg.read_text('utf-8') and 'Lsrc_uR__' not in tg.read_text('utf-8')
        m_calls = {{}}; maint.connect = lambda _u: 'J'; maint.configure_management_view = lambda *_a, **_k: m_calls.setdefault('Manage', ''); maint.configure_job = lambda _j, name, _c, **_k: m_calls.setdefault(name, _c); maint.main([cfg_url, 'lyrical', 'poc_fs'])
        assert 'Manage' not in m_calls and 'import_upstream' not in m_calls and 'TimerTrigger' not in m_calls['Lrel_poc_fs_reconfigure-jobs'] and 'source_prefix = "Lsrc_poc_fs"' in m_calls['Lrel_poc_fs_trigger-broken-with-non-broken-upstream'] and 'TimerTrigger' not in m_calls['Lrel_poc_fs_trigger-broken-with-non-broken-upstream']
    """
    proc = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=45,
    )
    after = {m for m in sys.modules if m == "ros_buildfarm" or m.startswith("ros_buildfarm.")}
    assert after == before and proc.returncode == 0, proc.stdout + proc.stderr
