"""Hermetic unit tests for BootstrapFlow safety gating, convergence ordering, and config tarballs."""

import base64
import io
import tarfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from buildfarm_tools.orchestration import bootstrap_flow as bf
from tests import fakes

type Patch = Mapping[str, Any] | None


def _open_b64_tar(b64_payload: str) -> tarfile.TarFile:
    return tarfile.open(fileobj=io.BytesIO(base64.b64decode(b64_payload)), mode="r")


def _write_configs(ws: Path, idx_patch: Patch = None, rel_patch: Patch = None) -> None:
    cfg, keys = ws / "submodules/ros_buildfarm_config", [bf.GPG_KEY_PLACEHOLDER]
    (cfg / "lyrical").mkdir(parents=True, exist_ok=True)
    idx = {"jenkins_url": "http://jenkins:8080", "notification_emails": []}
    idx |= {"distributions": {"lyrical": {"notification_emails": []}}}
    idx |= {"prerequisites": {"debian_repository_keys": keys}, **(idx_patch or {})}
    rel = {"notifications": {"emails": [], "maintainers": False}, "repositories": {"keys": keys}}
    rel |= {"target_repository": "http://repo/ubuntu/building", **(rel_patch or {})}
    (cfg / "index.yaml").write_text(yaml.safe_dump(idx, sort_keys=False), "utf-8")
    (cfg / "lyrical/release-build.yaml").write_text(yaml.safe_dump(rel, sort_keys=False), "utf-8")


def test_tampered_configs_abort_before_any_docker_jenkins_or_generator_call(tmp_path: Path) -> None:
    local = bf.DEFAULT_LOCAL_JENKINS_URL
    for idx_patch, rel_patch, url in (
        ({"jenkins_url": "https://build.ros2.org"}, None, local),
        ({"notification_emails": ["maintainers@ros.org"]}, None, local),
        (None, {"target_repository": "http://repo.ros2.org/ubuntu/building"}, local),
        (None, None, "https://build.ros2.org"),
    ):
        _write_configs(tmp_path, idx_patch, rel_patch)
        docker, jenkins = fakes.FakeDockerAdapter(), fakes.FakeJenkinsAdapter()
        sec, gen_calls = fakes.FakeSecretsProvisioner(), []
        rec = lambda _c, cmd, _e, g=gen_calls: g.append(list(cmd))
        flow = bf.BootstrapFlow(docker, sec, tmp_path, jenkins, None, rec, url)
        with pytest.raises(core.SafetyViolationError):
            flow.bootstrap(core.DeadlineContext.from_timeout(60.0))
        assert docker.calls == [] and jenkins.calls == [] and gen_calls == []
        assert url == local or sec.calls == []


def test_bootstrap_exact_convergence_order_and_rendered_config_archive(tmp_path: Path) -> None:
    _write_configs(tmp_path)
    (tmp_path / "pipeline-library/vars").mkdir(parents=True)
    (tmp_path / "pipeline-library/vars/rosReleaseSourceDeb.groovy").write_text("def call() {}\n")
    ev: list[str] = []
    clock, docker = fakes.FakeClock(event_log=ev), fakes.FakeDockerAdapter(event_log=ev)
    err = core.JenkinsEndpointBlockedError("Jenkins starting (503)")
    jenkins = fakes.FakeJenkinsAdapter(quieting_down=True, error=err, event_log=ev)
    clock.on_sleep = lambda _s: setattr(jenkins, "error", None)
    gen_calls: list[tuple[list[str], dict[str, str]]] = []

    def _gen(_ctx: core.DeadlineContext, cmd: Sequence[str], env: Mapping[str, str]) -> None:
        ev.append(f"gen:{Path(cmd[1]).name}")
        gen_calls.append((list(cmd), dict(env)))

    sec_p = fakes.FakeSecretsProvisioner(event_log=ev)
    flow = bf.BootstrapFlow(docker, sec_p, tmp_path, None, lambda _u, _pw: jenkins, _gen)
    w_m, d_m = core.OrchestrationMode.WAVE_ORCHESTRATOR, core.DockerMode.SHARED_GENERATOR_AND_BASE
    opts = bf.BootstrapOptions(True, w_m, d_m, "registry:5000/ros-buildfarm/base", True)
    secrets = flow.bootstrap(core.DeadlineContext.from_timeout(300.0, clock=clock), opts)
    r_c, j_c, a_c = adp.REPO_CONTAINER, adp.JENKINS_CONTAINER, adp.AGENT_CONTAINER
    execs = [(c[1], c[2], c[3], c[4], c[5]) for c in docker.calls if c[0] == "exec_command"]
    s0, s1, s4 = execs[0][1][2], execs[1][1][2], execs[4][1][2]
    assert [c[0] for c in execs] == [r_c, r_c, r_c, j_c, j_c, r_c, r_c, r_c, a_c, a_c]
    assert not any("git push" in " ".join(argv) for _, argv, *_ in execs)
    assert bf.PIPELINE_LIB_BARE_REPO in s0 and "--branch main" in s0
    assert f"--branch {bf.DEFAULT_ROS_BUILDFARM_BRANCH}" in s1 and execs[2][1] == execs[7][1]
    assert execs[2][1] == list(bf.GIT_DAEMON_CMD) and execs[3][3] == {"CHEF_LICENSE": "accept"}
    assert "dna-jenkins.json" in execs[3][1][-1] and "dna-repo.json" in execs[5][1][-1]
    assert bf.JENKINS_AGENT_INI_PATH in s4 and "umask 077" in s4 and "chmod 0600" in s4
    assert secrets.admin_password in execs[4][4] and bf.REPO_CONFIG_DIR in execs[6][1][2]
    assert "dna-agent.json" in execs[8][1][-1] and jenkins.quieting_down is False
    assert execs[9][:3] == (a_c, ["ccache", "--max-size=5G"], "jenkins-agent")
    dx = "docker.exec_command"
    k1 = (f"{dx}:rosbf-jenkins:/opt/cinc/bin/cinc-solo", "clock.sleep:2")
    k2 = ("jenkins.cancel_quiet_down", f"{dx}:rosbf-jenkins:sh")
    keys = (*k1, *k2, f"{dx}:rosbf-agent-amd64:ccache", "gen:generate_release_maintenance_jobs.py")
    assert [ev.index(k) for k in keys] == sorted(ev.index(k) for k in keys)
    with _open_b64_tar(execs[6][4]) as tf:
        r_idx = yaml.safe_load(tf.extractfile("index.yaml").read())  # type: ignore[union-attr]
        r_rel = yaml.safe_load(tf.extractfile("lyrical/release-build.yaml").read())  # type: ignore[union-attr]
    gpg = [secrets.gpg_public_key]
    assert r_idx["prerequisites"]["debian_repository_keys"] == r_rel["repositories"]["keys"] == gpg
    assert r_rel["pipeline_jobs"] is True and r_rel["prebaked_base_image"] is True
    assert r_rel["ros_buildfarm_repository_version"] == "rossif/lyrical-pipelines-iter2"
    assert r_rel["orchestration_mode"] == w_m.value and r_rel["docker_mode"] == d_m.value
    assert r_rel["docker_base_image_override"] == "registry:5000/ros-buildfarm/base"
    base_a = [bf.DEFAULT_CONFIG_URL, "lyrical", "default"]
    pkg_a = [*base_a, "--package-names", *core.TIER_1A_PACKAGES]
    assert [g[0][2:] for g in gen_calls] == [base_a, pkg_a]
    assert gen_calls[1][1]["ROS_BUILDFARM_REPOSITORY_URL"] == bf.DEFAULT_ROS_BUILDFARM_URL
    assert gen_calls[1][1]["ROS_BUILDFARM_REPOSITORY_VERSION"] == bf.DEFAULT_ROS_BUILDFARM_BRANCH


def test_reconfigure_jobs_skips_cinc_seeds_placeholder_and_clears_override(tmp_path: Path) -> None:
    _write_configs(tmp_path, rel_patch={"docker_base_image_override": "stale:tag"})
    docker, gen_calls = fakes.FakeDockerAdapter(), []
    rec = lambda _c, cmd, _e: gen_calls.append(list(cmd))
    flow = bf.BootstrapFlow(docker, fakes.FakeSecretsProvisioner(), tmp_path, None, None, rec)
    flow.reconfigure_jobs(core.DeadlineContext.from_timeout(60.0))
    assert not any("cinc-solo" in " ".join(c[2]) for c in docker.calls) and len(gen_calls) == 2
    with _open_b64_tar(docker.calls[0][5]) as seed, _open_b64_tar(docker.calls[3][5]) as cfg:
        assert seed.getnames() == [".keep"]
        r_rel = yaml.safe_load(cfg.extractfile("lyrical/release-build.yaml").read())  # type: ignore[union-attr]
    assert "docker_base_image_override" not in r_rel and r_rel["pipeline_jobs"] is False
    assert r_rel["ros_buildfarm_repository_version"] == bf.DEFAULT_ROS_BUILDFARM_BRANCH

    (tmp_path / ".git").write_text("gitdir: /virtual/main/.git/worktrees/wt\n", "utf-8")
    with pytest.raises(FileNotFoundError, match="ros_buildfarm/setup.py"):
        flow.reconfigure_jobs(core.DeadlineContext.from_timeout(60.0))
    (tmp_path / "submodules/ros_buildfarm").mkdir(parents=True, exist_ok=True)
    (tmp_path / "submodules/ros_buildfarm/setup.py").write_text("from setuptools import setup\n")
    (tmp_path / "submodules/ros_buildfarm_config/index.yaml").unlink()
    with pytest.raises(FileNotFoundError, match="ros_buildfarm_config/index.yaml"):
        flow.reconfigure_jobs(core.DeadlineContext.from_timeout(60.0))
    _write_configs(tmp_path)
    flow.reconfigure_jobs(core.DeadlineContext.from_timeout(60.0))
