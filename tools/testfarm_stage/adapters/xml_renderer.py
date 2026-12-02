"""Subprocess-isolated ros_buildfarm XML renderer and in-memory fake for Option 1A staging."""

import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

from buildfarm_tools.core.errors import CommandExecutionError
from buildfarm_tools.core.models import TIER_1A_PACKAGES
from testfarm_stage.core import naming_policy as np
from testfarm_stage.core.models import RenderedStageBundle, TopologySelection

_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_TESTFARM_ROSBF_DIR = _REPO_ROOT / "submodules/testfarm/ros_buildfarm"
DEFAULT_TESTFARM_CONFIG_DIR = _REPO_ROOT / "submodules/testfarm/ros_buildfarm_config"
_RENDER_DRIVER = """\
import contextlib, json, pathlib, sys, tempfile
from types import SimpleNamespace
cfg_dir, cfg_url, mode = pathlib.Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3]
slice_pkgs, offline = json.loads(sys.argv[4]), (json.loads(sys.argv[5]) if sys.argv[5] else None)
pfx = cfg_url.rsplit("/", 1)[0] + "/"
with contextlib.redirect_stdout(sys.stderr):
    import ros_buildfarm.config as rbf_cfg, ros_buildfarm.config.loader as rbf_ldr
    _orig = rbf_ldr.load_url
    def _load(u, *a, **kw):
        r = cfg_url.rsplit("/", 1)[-1] if u == cfg_url else (u[len(pfx):] if u.startswith(pfx) else (u if "://" not in u else None))
        fp = pathlib.Path(u[7:]).resolve() if r is None and u.startswith("file://") else ((cfg_dir / r).resolve() if r is not None else None)
        if fp is not None and (r is not None or fp.is_relative_to(cfg_dir)):
            if not fp.is_relative_to(cfg_dir): raise ValueError(f"Escapes config_dir: {u}")
            return fp.read_bytes() if kw.get("skip_decode") else fp.read_text("utf-8")
        return _orig(u, *a, **kw)
    rbf_ldr.load_url = rbf_cfg.load_url = _load
    from ros_buildfarm import release_job as rj
    from ros_buildfarm.common import get_release_job_prefix
    from ros_buildfarm.scripts.release import generate_release_maintenance_jobs as maint
    if offline is not None:
        from catkin_pkg.package import parse_package_string as pps
        h, f = '<package format="3"><version>1.0.0</version><description>d</description>', '<maintainer email="m@e.org">m</maintainer><license>Apache-2.0</license></package>'
        ps = {n: pps(f"{h}<name>{n}</name>" + "".join(f"<depend>{d}</depend>" for d in ds) + f) for n, ds in offline.items()}
        rp = lambda n: SimpleNamespace(release_repository=SimpleNamespace(version="1.0.0-1", url=f"https://github.com/ros2-gbp/{n}-release.git", package_names=[n]))
        dist = SimpleNamespace(release_packages={n: SimpleNamespace(repository_name=n) for n in ps}, repositories={n: rp(n) for n in ps})
        rj.get_index = lambda _u: SimpleNamespace(distributions={"lyrical": {"distribution_type": "ros2"}})
        rj.get_distribution_file, rj._get_and_parse_distribution_cache = (lambda *_a, **_k: dist), (lambda *_a, **_k: dict(ps))
    views, jobs, cfg = {}, {}, rbf_cfg.get_index(cfg_url)
    bfs = rbf_cfg.get_release_build_files(cfg, "lyrical")
    with tempfile.TemporaryDirectory() as td:
        for b in ("poc_fs", "poc_pipe") if mode == "both" else (mode,):
            bd = pathlib.Path(td) / b; bd.mkdir()
            rj.configure_release_jobs(cfg_url, "lyrical", b, groovy_script=str(bd / "reconfigure.groovy"))
            vc, jc = bd / "view_configs", bd / "job_configs"
            views |= {p.name: p.read_text("utf-8") for p in sorted(vc.iterdir())} if vc.is_dir() else {}
            jobs |= {p.name.split(" ", 1)[1]: p.read_text("utf-8") for p in sorted(jc.iterdir())} if jc.is_dir() else {}
            if b == "poc_fs":
                a = SimpleNamespace(config_url=cfg_url, rosdistro_name="lyrical", release_build_name=b)
                jobs[f"{get_release_job_prefix('lyrical', b)}_trigger-jobs"] = maint.get_trigger_jobs_job_config(a, cfg, bfs[b])
    cn, cx = rj.configure_clean_slice_packages_job("lyrical", "resolute", slice_pkgs)
    jobs[cn] = cx
print(json.dumps({"views": views, "jobs": jobs}))
"""


@runtime_checkable
class StageXmlRendererPort(Protocol):
    def render(
        self, topology: TopologySelection = TopologySelection.BOTH
    ) -> RenderedStageBundle: ...


@dataclass(frozen=True)
class SubprocessStageXmlRenderer:
    ros_buildfarm_dir: Path = DEFAULT_TESTFARM_ROSBF_DIR
    config_dir: Path = DEFAULT_TESTFARM_CONFIG_DIR
    config_url: str = np.CANONICAL_TESTFARM_CONFIG_URL
    offline_packages: Mapping[str, Sequence[str]] | None = None
    timeout_seconds: float = 120.0
    slice_packages: Sequence[str] = TIER_1A_PACKAGES

    def render(self, topology: TopologySelection = TopologySelection.BOTH) -> RenderedStageBundle:
        mode = TopologySelection(topology)
        r_dir, c_dir = self.ros_buildfarm_dir.resolve(), self.config_dir.resolve()
        off = ""
        if self.offline_packages is not None:
            off = json.dumps({k: list(v) for k, v in self.offline_packages.items()})
        sp, t, u = json.dumps(list(self.slice_packages)), self.timeout_seconds, self.config_url
        cmd = (sys.executable, "-c", _RENDER_DRIVER, str(c_dir), u, mode.value, sp, off)
        if not r_dir.is_dir() or not c_dir.is_dir():
            raise CommandExecutionError(cmd[:2], 2, f"Missing renderer dir: {r_dir} / {c_dir}")
        env = {**os.environ, "PYTHONPATH": str(r_dir)}
        try:
            proc = subprocess.run(
                cmd, check=False, capture_output=True, text=True, timeout=t, cwd=str(c_dir), env=env
            )
        except subprocess.TimeoutExpired as exc:
            raise CommandExecutionError(cmd[:2], 124, f"Timed out ({t}s)") from exc
        if proc.returncode != 0:
            raise CommandExecutionError(cmd[:2], proc.returncode, proc.stderr, proc.stdout)
        try:
            data = json.loads(proc.stdout)
        except ValueError as exc:
            raise CommandExecutionError(cmd[:2], 1, proc.stderr or "Bad JSON", proc.stdout) from exc
        bundle = RenderedStageBundle(topology=mode, views=data["views"], jobs=data["jobs"])
        np.validate_rendered_bundle(bundle)
        return bundle


def _fake_job_xml(name: str, cfg_url: str) -> str:
    if name.startswith(("Lsrc_poc_pipe_", "Lbin_poc_pipe_")):
        s = "dockerMode: 'baseline', uploadMode: 'publish-over-ssh', sshConfigName: 'repo'"
        return f"<flow-definition><definition><script>{s}</script></definition><triggers/></flow-definition>"
    if name == "Lrel_poc_pipe_pipeline-trigger-wave":
        return "<flow-definition><definition><script>dockerMode: 'baseline'</script></definition><triggers/></flow-definition>"
    if "_trigger-jobs" in name or "_sync-packages-to-testing" in name:
        return f"<project><triggers/><builders><shell>{cfg_url}</shell></builders><recipients/></project>"
    return "<project><triggers/><recipients/></project>"


@dataclass
class FakeStageXmlRenderer:
    events: list[str] = field(default_factory=list)
    config_url: str = np.CANONICAL_TESTFARM_CONFIG_URL

    def render(self, topology: TopologySelection = TopologySelection.BOTH) -> RenderedStageBundle:
        mode = TopologySelection(topology)
        self.events.append(f"renderer.render:{mode.value}")
        views = {
            v: f"<hudson.model.ListView><name>{v}</name></hudson.model.ListView>"
            for v in np.expected_poc_view_names(mode)
        }
        jobs = {j: _fake_job_xml(j, self.config_url) for j in np.expected_poc_job_names(mode)}
        bundle = RenderedStageBundle(topology=mode, views=views, jobs=jobs)
        np.validate_rendered_bundle(bundle)
        return bundle
