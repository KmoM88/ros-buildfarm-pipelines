"""Hermetic subprocess XML renderer and Option 1A bundle validator contract tests."""

import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from buildfarm_tools.core.errors import CommandExecutionError, SafetyViolationError
from buildfarm_tools.core.models import TIER_1A_PACKAGES
from testfarm_stage import adapters as ta
from testfarm_stage import core as tc

OFFLINE_DEPS: dict[str, tuple[str, ...]] = {p: () for p in TIER_1A_PACKAGES} | {
    "ament_cmake_core": ("ament_package",),
    "rcutils": ("ament_cmake",),
}
_STUB_CFG = """\
from types import SimpleNamespace
import yaml
from .loader import load_url
def get_index(url):
    base, d = url.rsplit('/', 1)[0], yaml.safe_load(load_url(url))
    rbs = {k: f'{base}/{v}' for k, v in d['distributions']['lyrical']['release_builds'].items()}
    return SimpleNamespace(url=url, distributions={'lyrical': {'release_builds': rbs}})
def get_release_build_files(cfg, dist):
    return {k: yaml.safe_load(load_url(u)) for k, u in cfg.distributions[dist]['release_builds'].items()}
"""
_STUB_RJ = """\
import pathlib, ros_buildfarm.config as rbf_cfg
def get_index(_u): raise AssertionError('unintercepted rosdistro')
def get_distribution_file(*_a, **_k): raise AssertionError('unintercepted dist')
def _get_and_parse_distribution_cache(*_a, **_k): raise AssertionError('unintercepted cache')
def configure_clean_slice_packages_job(distro, code, pkgs, job_name='Lrel_poc_clean-slice-packages'):
    debs = ' '.join(f'ros-{distro}-{p.replace(\"_\", \"-\")}' for p in pkgs)
    return job_name, f'<project><triggers/><shell>reprepro --waitforlock 60 removesrc {code} {debs}</shell></project>'
def configure_release_jobs(cfg_url, distro, build, groovy_script=None, **_kw):
    print(f'noisy stdout for {build}')
    bf = rbf_cfg.get_release_build_files(rbf_cfg.get_index(cfg_url), distro)[build]
    assert set(_get_and_parse_distribution_cache(get_index(cfg_url), distro, bf['slice_packages'])) >= set(bf['slice_packages'])
    vc, jc = pathlib.Path(groovy_script).parent / 'view_configs', pathlib.Path(groovy_script).parent / 'job_configs'
    vc.mkdir(); jc.mkdir()
    for v in (f'Lsrc_{build}_uR', f'Lbin_{build}_uR64', f'Lrel_{build}'):
        (vc / v).write_text(f'<hudson.model.ListView><name>{v}</name></hudson.model.ListView>', 'utf-8')
    jobs = {f'Lrel_{build}_import-package': '<project><triggers/><recipients/></project>', f'Lrel_{build}_sync-packages-to-testing_resolute_amd64': f'<project><triggers/><shell>{cfg_url}</shell><recipients/></project>'}
    px = \"<flow-definition><definition><script>dockerMode: 'baseline', uploadMode: 'publish-over-ssh', sshConfigName: 'repo'</script></definition><triggers/></flow-definition>\"
    for p in bf['slice_packages']:
        for j in (f'Lsrc_{build}_uR__{p}__ubuntu_resolute__source', f'Lbin_{build}_uR64__{p}__ubuntu_resolute_amd64__binary'):
            jobs[j] = px if bf['pipeline_jobs'] else '<project><triggers/><recipients/></project>'
    if bf['pipeline_jobs']:
        jobs[f'Lrel_{build}_pipeline-trigger-wave'] = \"<flow-definition><definition><script>dockerMode: 'baseline'</script></definition><triggers/></flow-definition>\"
    for i, (jn, jx) in enumerate(jobs.items(), 1):
        (jc / f'{i:02d} {jn}').write_text(jx, 'utf-8')
"""


def _write_stub_tree(tmp_path: Path) -> tuple[Path, Path]:
    rosbf, cfg = tmp_path / "rosbf", tmp_path / "cfg"
    (cfg / "lyrical").mkdir(parents=True)
    rbs = {"poc_fs": "lyrical/fs.yaml", "poc_pipe": "lyrical/pipe.yaml"}
    idx = {"distributions": {"lyrical": {"release_builds": rbs}}}
    (cfg / "index.yaml").write_text(yaml.safe_dump(idx), "utf-8")
    for fn, pipe in (("fs.yaml", False), ("pipe.yaml", True)):
        bf = {"pipeline_jobs": pipe, "slice_packages": list(TIER_1A_PACKAGES)}
        (cfg / "lyrical" / fn).write_text(yaml.safe_dump(bf), "utf-8")
    m_py = "def get_trigger_jobs_job_config(a, c, b): return f'<project><triggers/><shell>{a.config_url}</shell><recipients/></project>'\n"
    stubs = (
        ("common.py", "def get_release_job_prefix(d, b=None): return f'{d[0].upper()}rel_{b}'\n"),
        ("release_job.py", _STUB_RJ),
        ("config/__init__.py", _STUB_CFG),
        ("config/loader.py", "def load_url(u, *a, **kw): raise AssertionError(u)\n"),
        ("scripts/release/generate_release_maintenance_jobs.py", m_py),
    )
    for rel, src in stubs:
        fp = rosbf / "ros_buildfarm" / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(src, "utf-8")
    return rosbf, cfg


def test_subprocess_renderer_fake_and_negative_bundle_contracts(tmp_path: Path) -> None:
    rosbf, cfg = _write_stub_tree(tmp_path)
    rbf_mods = lambda: {k for k in sys.modules if k.split(".")[0] == "ros_buildfarm"}
    mods0 = rbf_mods()
    sub = ta.SubprocessStageXmlRenderer(rosbf, cfg, offline_packages=OFFLINE_DEPS)
    fake = ta.FakeStageXmlRenderer()
    assert isinstance(sub, ta.StageXmlRendererPort) and isinstance(fake, ta.StageXmlRendererPort)
    modes = (tc.TopologySelection.BOTH, tc.TopologySelection.POC_FS, tc.TopologySelection.POC_PIPE)
    for rdr in (sub, fake):
        bs = [rdr.render(m) for m in modes]
        assert [(len(b.jobs), len(b.views)) for b in bs] == [(59, 6), (30, 3), (30, 3)]
        assert tc.CANONICAL_TESTFARM_CONFIG_URL in bs[0].jobs["Lrel_poc_fs_trigger-jobs"]
    assert rbf_mods() == mods0
    for bad_dir in (tmp_path / "missing", tmp_path):
        with pytest.raises(CommandExecutionError):
            ta.SubprocessStageXmlRenderer(bad_dir, cfg).render()
    base = fake.render(tc.TopologySelection.BOTH)
    ps = "Lsrc_poc_pipe_uR__rcutils__ubuntu_resolute__source"
    ft, cj = "Lrel_poc_fs_trigger-jobs", tc.CLEAN_SLICE_JOB_NAME
    px, tx = base.jobs[ps], base.jobs[ft]
    rev, tmr = "<jenkins.triggers.ReverseBuildTrigger/>", "<hudson.triggers.TimerTrigger/>"
    for jn, bad_xml in (
        (ps, px.replace("<triggers/>", f"<triggers>{rev}</triggers>")),
        (ps, "<project>dockerMode: 'baseline'</project>"),
        (ft, tx + "<!-- file:///tmp/leak -->"),
        (ft, tx + "<!-- http://jenkins:8080 -->"),
        (ps, px.replace("baseline", "ament-base")),
        (ps, px.replace("publish-over-ssh", "sshagent")),
        (ft, tx.replace("<recipients/>", "<recipients>dev@ros.org</recipients>")),
        (ft, tx.replace("<triggers/>", f"<triggers>{tmr}</triggers>")),
        (cj, "<project><shell>reprepro clearvanished</shell></project>"),
        (cj, "<project><shell>reprepro deleteunreferenced</shell></project>"),
        (ft, "<project><triggers/><recipients/></project>"),
        (cj, "<not-closed>"),
    ):
        with pytest.raises(SafetyViolationError):
            tc.validate_rendered_bundle(replace(base, jobs={**base.jobs, jn: bad_xml}))
    rsrc = "Rsrc_uR__rcutils__ubuntu_resolute__source"
    for bad_b, kw in (
        (replace(base, views={**base.views, "Manage": "<v/>"}), {}),
        (replace(base, jobs={**base.jobs, rsrc: "<project/>"}), {}),
        (replace(base, jobs={k: v for k, v in base.jobs.items() if k != cj}), {}),
        (base, {"existing_non_poc_views": ("Lsrc_poc_fs_uR",)}),
        (base, {"existing_non_poc_jobs": (ft,)}),
    ):
        with pytest.raises(SafetyViolationError):
            tc.validate_rendered_bundle(bad_b, **kw)  # type: ignore[arg-type]


def test_live_testfarm_submodules_when_populated() -> None:
    r_ok = (ta.DEFAULT_TESTFARM_ROSBF_DIR / "setup.py").is_file()
    c_ok = (ta.DEFAULT_TESTFARM_CONFIG_DIR / "lyrical/release-poc-pipe.yaml").is_file()
    if not (r_ok and c_ok):
        pytest.skip("testfarm submodules not populated in this worktree")
    probe = "from ros_buildfarm import release_job as r; raise SystemExit(0 if hasattr(r, 'configure_clean_slice_packages_job') else 1)"
    env = {**os.environ, "PYTHONPATH": str(ta.DEFAULT_TESTFARM_ROSBF_DIR)}
    res = subprocess.run([sys.executable, "-c", probe], check=False, capture_output=True, env=env)
    if res.returncode != 0:
        pytest.skip("configure_clean_slice_packages_job not yet wired in testfarm ros_buildfarm")
    bundle = ta.SubprocessStageXmlRenderer(offline_packages=OFFLINE_DEPS).render()
    assert (len(bundle.jobs), len(bundle.views)) == (59, 6)
