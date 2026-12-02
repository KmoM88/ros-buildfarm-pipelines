"""Hermetic unit tests for ExperimentRunner Scenarios S1-S4, drain barriers, and export ordering."""

from types import SimpleNamespace
from typing import Any

import pytest

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from buildfarm_tools import orchestration as orch
from tests import fakes

SLICE = ("ament_package", "rcutils", "rmw", "rcl", "rclcpp")
SRC_JOBS, BIN_JOBS = tuple(f"Lsrc_uR__{p}" for p in SLICE), tuple(f"Lbin_uR64__{p}" for p in SLICE)
DEBS = {f"ros-lyrical-{p.replace('_', '-')}" for p in SLICE}


def test_s1_s2_s3_s4_lifecycle_and_invariants() -> None:
    ev, opts_log, mode = [], [], "s1_pa"
    clock, jenkins = fakes.FakeClock(0.0, events=ev), fakes.FakeJenkinsAdapter(events=ev)
    docker = fakes.FakeDockerAdapter(anonymous_volumes=3, events=ev)
    reprepro, store = fakes.FakeRepreproAdapter(events=ev), fakes.FakeArtifactStore(events=ev)
    secs = (core.SectionTiming("build dockerfile", 4.0), core.SectionTiming("compile", 20.0))

    def _next_add(j: str, st: str, dur: float = 10.0, num: int | None = None) -> None:
        n = num if num is not None else max(jenkins.builds.get(j, ()), default=0) + 1
        jenkins.add_build(core.BuildRecord(j, n, st, dur, 100.0, "1.0-1", secs))

    def _reconfig(ctx: core.DeadlineContext, opts: orch.BootstrapOptions) -> None:
        ctx.check()
        opts_log.append(opts)
        tag = "<flow-definition/>" if opts.pipeline_jobs else "<project/>"
        util = (orch.PREPARE_BASE_IMAGES_JOB, orch.PIPELINE_WAVE_JOB) if opts.pipeline_jobs else ()
        for j in (*SRC_JOBS, *BIN_JOBS, orch.SYNC_TESTING_JOB, *util):
            jenkins.create_or_update_job(j, tag)

    def _on_invoke(job: str, _p: Any) -> int:
        if job in (orch.PREPARE_BASE_IMAGES_JOB, orch.SYNC_TESTING_JOB):
            _next_add(job, "SUCCESS")
            jenkins.set_job_state(job, running=job == orch.SYNC_TESTING_JOB)
        elif job in (SRC_JOBS[0], orch.PIPELINE_WAVE_JOB):
            is_s1, is_s3 = mode == "s1_pa", mode == "s3_pa"
            for j in (*SRC_JOBS, *(BIN_JOBS if is_s1 else (BIN_JOBS[:-1] if is_s3 else ()))):
                _next_add(j, "SUCCESS", 24.0 if j in BIN_JOBS else 5.0)
            for b in () if is_s1 else ((BIN_JOBS[-1],) if is_s3 else BIN_JOBS[:2]):
                _next_add(b, "RUNNING", 0.0)
            reprepro.packages["building"] = set(DEBS) if is_s1 else set()
            if is_s1:
                _on_invoke(orch.SYNC_TESTING_JOB, None)
            elif not is_s3:
                jenkins.queue_items = [adp.QueueItemInfo(i, b) for i, b in enumerate(BIN_JOBS[2:])]
        return 1

    def _on_chaos(kind: str) -> None:
        if kind == "sigkill":
            jenkins.error = core.JenkinsOperationError("Connection refused")
            return
        ok = mode != "s2_fs"
        for b in BIN_JOBS if ok else BIN_JOBS[:2]:
            cur = max(jenkins.builds.get(b, ()), default=0)
            st_s, n = ("SUCCESS" if ok else "ABORTED"), (cur if jenkins.jobs[b].running else None)
            _next_add(b, st_s, 15.0, n)
            jenkins.set_job_state(b, running=False)
        reprepro.packages["building"] = set(DEBS) if ok else set()
        reprepro.packages["testing"] = set(DEBS) if mode == "s3_pa" else set()
        jenkins.queue_items.clear()
        jenkins.quieting_down, jenkins.error = True, core.JenkinsEndpointBlockedError("503")

    def _on_sleep(_s: float) -> None:
        jenkins.error = None
        if orch.SYNC_TESTING_JOB in jenkins.jobs and jenkins.jobs[orch.SYNC_TESTING_JOB].running:
            jenkins.set_job_state(orch.SYNC_TESTING_JOB, running=False)
            reprepro.packages["testing"] = set(reprepro.packages["building"])

    jenkins.on_invoke, docker.on_chaos, clock.on_sleep = _on_invoke, _on_chaos, _on_sleep
    mgr = orch.StorageManager(jenkins, docker, reprepro, store)
    boot = SimpleNamespace(reconfigure_jobs=_reconfig)
    runner = orch.ExperimentRunner(jenkins, docker, reprepro, mgr, store, boot)  # type: ignore[arg-type]
    jenkins.create_or_update_job(BIN_JOBS[0], "<project/>")
    _next_add(BIN_JOBS[0], "SUCCESS", 18.0)
    ev.clear()
    ctx, idx = core.DeadlineContext.from_timeout(300.0, clock=clock), ev.index
    w_m, d_m = core.OrchestrationMode.WAVE_ORCHESTRATOR, core.DockerMode.SHARED_GENERATOR_AND_BASE

    s1 = runner.run_s1(ctx, orch.ExperimentConfig(True, w_m, d_m, package_names=SLICE))
    assert s1.succeeded_count == len(SLICE) and s1.mean_compile_seconds == 20.0
    assert opts_log[-1].prebaked_base_image and len(store.read_jsonl(orch.WAVES_ARTIFACT)) == 1
    p1, p2 = orch.PREPARE_BASE_IMAGES_JOB, orch.PIPELINE_WAVE_JOB
    c_ev = f"jenkins.create_or_update_job:{BIN_JOBS[0]}"
    assert idx(f"artifact_store.append_jsonl:{orch.BUILDS_ARTIFACT}") < idx(c_ev)
    assert idx(f"jenkins.invoke_job:{p1}") < idx(f"jenkins.invoke_job:{p2}")
    assert idx("clock.sleep:2") < idx("reprepro.list_packages:testing:resolute")

    mode = "s2_fs"
    fs = runner.run_s2(ctx, orch.ExperimentConfig(False, package_names=SLICE))
    assert (fs.in_flight_survival_rate, fs.cascade_completed, fs.recovery_seconds) == (0.0, 0, 2.0)
    mode = "s2_pa"
    pa = runner.run_s2(ctx, orch.ExperimentConfig(True, package_names=SLICE))
    assert pa.in_flight_survival_rate == 100.0 and pa.apt_packages_verified == len(SLICE)
    ev.clear()
    mode = "s3_pa"
    s3 = runner.run_s3(ctx, orch.ExperimentConfig(True, w_m, min_running=3, package_names=SLICE))
    assert s3.in_flight_survival_rate == 100.0 and s3.apt_packages_verified == len(SLICE)
    q_ev = "jenkins.cancel_quiet_down"
    assert idx("docker.sigkill_jenkins_jvm") < idx("docker.start_jenkins_service") < idx(q_ev)

    docker.anonymous_volumes = 3
    pre, post = runner.run_s4(ctx)
    assert pre.anonymous_volumes == 3 and post.anonymous_volumes == 0 and post.reprepro_integrity_ok
    snaps = [r["label"] for r in store.read_jsonl(orch.STORAGE_SNAPSHOTS_ARTIFACT)]
    assert snaps == ["s4-pre-prune", "s4-post-prune"]
    docker.prune_agent_docker = lambda *_a, **_k: None  # type: ignore[method-assign]
    docker.anonymous_volumes = 1
    with pytest.raises(core.StorageIntegrityError):
        runner.run_s4(ctx)


def test_iter2_prebaked_modes_and_mid_wave_ament_refresh_telemetry() -> None:
    w_m = core.OrchestrationMode.WAVE_ORCHESTRATOR
    for dm in (
        core.DockerMode.BUILDKIT_APT_CACHE,
        core.DockerMode.EPHEMERAL_RUN,
        core.DockerMode.AMENT_BASE,
    ):
        bo = orch.ExperimentConfig(True, w_m, dm, package_names=SLICE).to_bootstrap_options()
        assert bo.prebaked_base_image
        assert bo.docker_base_image_override == orch.DEFAULT_BASE_OVERRIDE
    assert not orch.ExperimentConfig(
        True, w_m, core.DockerMode.SHARED_GENERATOR
    ).to_bootstrap_options().prebaked_base_image

    clock, jenkins = fakes.FakeClock(0.0), fakes.FakeJenkinsAdapter()
    docker = fakes.FakeDockerAdapter(
        free_disk_bytes=120 * 1024**3, anonymous_volumes=2, ephemeral_binarydeb_images=0
    )
    reprepro, store = fakes.FakeRepreproAdapter(), fakes.FakeArtifactStore()
    secs = (
        core.SectionTiming("install binarydeb build-depends", 6.0),
        core.SectionTiming("Run Dockerfile - build binarydeb", 18.0),
    )
    util = (orch.SYNC_TESTING_JOB, orch.PREPARE_BASE_IMAGES_JOB, orch.PIPELINE_WAVE_JOB)
    for j in (*SRC_JOBS, *BIN_JOBS, *util):
        jenkins.create_or_update_job(j, "<flow-definition/>")

    def _invoke(job: str, _p: Any) -> int:
        n = max(jenkins.builds.get(job, ()), default=0) + 1
        if job == orch.PREPARE_BASE_IMAGES_JOB:
            jenkins.add_build(core.BuildRecord(job, n, "SUCCESS", 40.0 if n == 1 else 27.5, 10.0))
        elif job == orch.PIPELINE_WAVE_JOB:
            for s in SRC_JOBS:
                jenkins.add_build(core.BuildRecord(s, 1, "SUCCESS", 5.0, 20.0))
            _invoke(orch.PREPARE_BASE_IMAGES_JOB, {"ament_only": True})
            for b in BIN_JOBS:
                jenkins.add_build(core.BuildRecord(b, 1, "SUCCESS", 24.0, 30.0, "1.0-1", secs))
            docker.anonymous_volumes = 4
            reprepro.packages["building"] = reprepro.packages["testing"] = set(DEBS)
        return 1

    jenkins.on_invoke = _invoke
    mgr = orch.StorageManager(jenkins, docker, reprepro, store)
    runner = orch.ExperimentRunner(jenkins, docker, reprepro, mgr, store)
    cfg = orch.ExperimentConfig(
        True, w_m, core.DockerMode.AMENT_BASE, reconfigure=False, package_names=SLICE
    )
    res = runner.run_s1(core.DeadlineContext.from_timeout(300.0, clock=clock), cfg)
    assert res.ament_refresh_seconds == pytest.approx(27.5)
    assert res.mean_install_deps_seconds == pytest.approx(6.0)
    assert (res.post_wave_anon_volumes, res.ephemeral_binarydeb_images) == (2, 0)
    exported = [(r["job_name"], r["build_number"]) for r in store.read_jsonl(orch.BUILDS_ARTIFACT)]
    assert (orch.PREPARE_BASE_IMAGES_JOB, 2) in exported
    assert (orch.PREPARE_BASE_IMAGES_JOB, 1) not in exported
