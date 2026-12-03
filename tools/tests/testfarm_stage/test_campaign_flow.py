"""Hermetic tests for Option 1A Scenario S1 A/B campaign and S2 reboot monitor flows."""

from typing import Any

import pytest
from fakes import FakeArtifactStore, FakeClock, FakeJenkinsAdapter

from buildfarm_tools import core as bc
from testfarm_stage import core as tc
from testfarm_stage import orchestration as to

approx, ST = pytest.approx, bc.SectionTiming
NON_POC, CLEAN = "Rsrc_uR__ament_package__ubuntu_resolute__source", tc.CLEAN_SLICE_JOB_NAME
W3 = to.campaign_flow.WAVE_3_PKGS
WAVE_3 = tuple(f"Lbin_poc_pipe_uR64__{p}__ubuntu_resolute_amd64__binary" for p in W3)
FS_SRC_S = (ST("Build Dockerfile - generate sourcedeb", 5.0), ST("Run Dockerfile - sdeb", 9.0))
S1, S2 = ST("binarydeb task", 5.0), ST("Build Dockerfile - task", 6.0)
FS_BIN_S = (S1, S2, ST("Build Dockerfile - build binarydeb", 8.0), ST("Run Dockerfile", 15.0))
PP_SRC_S = (*FS_SRC_S, ST("Upload artifacts", 1.5))
PP_BIN_S = (*FS_BIN_S, ST("Upload Artifacts", 2.0), ST("Import Package", 3.0))


def _done(jk: Any, job: str, dur: float = 10.0, s: tuple[ST, ...] = (), ok: bool = True) -> None:
    num = max(jk.builds.get(job, ()), default=0) + 1
    jk.add_build(bc.BuildRecord(job, num, "SUCCESS" if ok else "ABORTED", dur, sections=s))
    jk.set_job_state(job, queued=False, running=False, last_build_number=num)
    jk.queue_items = [q for q in jk.queue_items if q.job_name != job]


def test_run_s1_ab_campaigns_followup_sweep_and_publish_metrics() -> None:
    jobs = [*tc.expected_poc_job_names(tc.TopologySelection.BOTH), NON_POC]
    fs_src, fs_bins, pp_src, pp_bins = jobs[:13], jobs[13:26], jobs[29:42], jobs[42:55]
    (fs_imp, fs_sync, fs_trig), (pp_imp, pp_sync, pp_trig) = jobs[26:29], jobs[55:58]
    sweeps, out, store = 0, [], FakeArtifactStore()

    def _on_sleep(_s: float) -> None:
        nonlocal sweeps
        if jk.jobs[CLEAN].queued:
            _done(jk, CLEAN, 3.0)
        elif jk.jobs[fs_trig].queued:
            sweeps += 1
            _done(jk, fs_trig, 4.0)
            [_done(jk, j, 18.0, FS_SRC_S) for j in (fs_src if sweeps == 1 else ())]
            [_done(jk, j, 42.0, FS_BIN_S) for j in (fs_bins[:10] if sweeps == 1 else fs_bins[10:])]
            (_done(jk, fs_bins[10], 11.0, ok=False) if sweeps == 1 else None)
            _done(jk, fs_imp, 2.5 if sweeps == 1 else 3.5)
        elif jk.jobs[fs_sync].queued:
            _done(jk, fs_sync, 5.0)
        elif jk.jobs[pp_trig].queued:
            _done(jk, pp_trig, 60.0)
            [_done(jk, j, 18.0, PP_SRC_S) for j in pp_src]
            [_done(jk, j, 45.0, PP_BIN_S) for j in pp_bins]
            (_done(jk, pp_imp, 2.0), _done(jk, pp_sync, 4.0))

    ctx = bc.DeadlineContext.from_timeout(300.0, FakeClock(on_sleep=_on_sleep))
    jk, rj = FakeJenkinsAdapter(jobs=jobs), store.read_jsonl
    fs, pp = to.run_s1(ctx, jk, poll_seconds=5.0, artifact_store=store, output_fn=out.append)
    assert "jenkins.list_job_names" not in jk.events and sweeps == 2
    assert jk.calls.count(("invoke_job", fs_trig, {"args": "--missing-only"})) == 2
    assert ("invoke_job", pp_trig, None) in jk.calls and fs.duplicate_or_aborted_builds == 1
    assert (fs.succeeded_count, pp.succeeded_count, pp.duplicate_or_aborted_builds) == (13, 13, 0)
    assert (fs.total_builds_triggered, pp.total_builds_triggered) == (27, 26)
    assert (fs.mean_docker_build_1_seconds, fs.mean_compile_seconds) == approx((6.0, 15.0))
    assert (fs.mean_import_job_seconds, fs.mean_post_cleanup_publish_seconds) == approx((3.0, 6.0))
    assert (pp.mean_import_job_seconds, pp.mean_post_cleanup_publish_seconds) == approx((2.0, 4.25))
    txt = "\n".join(out)
    assert "https://build.test.ros2.org/view/Lsrc_poc_fs_uR/" in txt and f"{pp_trig}/1/" in txt
    assert (len(rj("s1_waves.jsonl")), len(rj("s1_builds.jsonl"))) == (2, 61)


def test_monitor_s2_wave3_reboot_503_quiet_down_and_resume() -> None:
    jobs = [*tc.expected_poc_job_names(tc.TopologySelection.POC_PIPE), NON_POC]
    pp_src, pp_bins, pp_sync, pp_trig = jobs[:13], jobs[13:26], jobs[27], jobs[28]
    phase, tick, out, store = "init", 0, [], FakeArtifactStore()

    def _on_sleep(_s: float) -> None:
        nonlocal phase, tick
        if jk.jobs[CLEAN].queued:
            _done(jk, CLEAN, 2.0)
        elif phase == "init" and jk.jobs[pp_trig].queued:
            jk.queue_items = [q for q in jk.queue_items if q.job_name != pp_trig]
            [_done(jk, j, 15.0) for j in (*pp_src, *pp_bins[:3])]
            [jk.set_job_state(j, running=True, last_build_number=1) for j in (pp_trig, *WAVE_3)]
            phase = "reboot"
        elif phase == "reboot":
            tick += 1
            if tick in (1, 2):
                jk.error = bc.JenkinsEndpointBlockedError("HTTP 503")
            elif tick in (3, 4):
                jk.error, jk.quieting_down = None, True
            else:
                jk.quieting_down, phase = False, "done"
                for j in WAVE_3:
                    jk.consoles[(j, 1)] = "Build\nResuming build after Jenkins restart\nDone\n"
                    _done(jk, j, 50.0)
                [_done(jk, j, 25.0) for j in pp_bins if j not in jk.builds]
                (_done(jk, pp_sync, 4.0), _done(jk, pp_trig, 180.0))

    ctx = bc.DeadlineContext.from_timeout(600.0, FakeClock(on_sleep=_on_sleep))
    jk, rj = FakeJenkinsAdapter(jobs=jobs), store.read_jsonl
    r = to.monitor_s2(ctx, jk, poll_seconds=10.0, artifact_store=store, output_fn=out.append)
    txt, snap = "\n".join(out), store.read_json("s2_pre_reboot_snapshot.json")
    assert "jenkins.list_job_names" not in jk.events and f"{WAVE_3[0]}/1/" in txt
    assert "READY FOR COORDINATED JENKINS RESTART" in txt and snap is not None
    surv = (r.in_flight_survived, r.resumed_after_restart_count, r.queued_or_downstream_completed)
    assert surv == (3, 3, 13) and r.observed_start_quiet_mode is True and r.sync_succeeded is True
    assert (r.controller_downtime_seconds, r.quiet_down_seconds) == approx((20.0, 20.0))
    assert (len(rj("s2_reboot_results.jsonl")), len(rj("s2_builds.jsonl"))) == (1, 28)
    jk2 = FakeJenkinsAdapter(jobs=jobs)
    [_done(jk2, j, 15.0) for j in (*pp_src, *pp_bins[:3], pp_sync)]
    [jk2.set_job_state(j, running=True, last_build_number=1) for j in (pp_trig, *WAVE_3)]
    rest = (*WAVE_3, *(b for b in pp_bins if b not in jk2.builds), pp_sync, pp_trig)
    ctx2 = bc.DeadlineContext.from_timeout(
        120.0, FakeClock(on_sleep=lambda _s: [_done(jk2, j, 20.0) for j in rest])
    )
    r2 = to.monitor_s2(ctx2, jk2, trigger_wave=False, poll_seconds=5.0, output_fn=lambda _: None)
    assert (r2.in_flight_survived, r2.queued_or_downstream_completed) == (3, 13)
    assert r2.sync_succeeded is True and "jenkins.list_job_names" not in jk2.events


def test_single_topology_s1_and_poc_fs_s2_reboot_control() -> None:
    jobs = [*tc.expected_poc_job_names(tc.TopologySelection.POC_FS), NON_POC]
    fs_src, fs_bins, fs_imp, fs_sync, fs_trig = jobs[:13], jobs[13:26], jobs[26], jobs[27], jobs[28]
    fs_w3 = tuple(f"Lbin_poc_fs_uR64__{p}__ubuntu_resolute_amd64__binary" for p in W3)

    def _s1_tick(_s: float) -> None:
        if jk1.jobs[CLEAN].queued:
            _done(jk1, CLEAN, 2.0)
        elif jk1.jobs[fs_trig].queued:
            _done(jk1, fs_trig, 4.0)
            [_done(jk1, j, 15.0, FS_SRC_S) for j in fs_src]
            [_done(jk1, j, 40.0, FS_BIN_S) for j in fs_bins]
            _done(jk1, fs_imp, 2.0)
        elif jk1.jobs[fs_sync].queued:
            _done(jk1, fs_sync, 3.0)

    jk1, store1 = FakeJenkinsAdapter(jobs=jobs), FakeArtifactStore()
    (fs_only,) = to.run_s1(
        bc.DeadlineContext.from_timeout(300.0, FakeClock(on_sleep=_s1_tick)),
        jk1,
        topology=tc.TopologySelection.POC_FS,
        poll_seconds=5.0,
        artifact_store=store1,
        output_fn=lambda _: None,
    )
    assert (fs_only.topology, fs_only.succeeded_count) == ("poc_fs", 13)
    assert len(store1.read_jsonl("s1_waves.jsonl")) == 1

    phase, tick, store2 = "init", 0, FakeArtifactStore()

    def _s2_tick(_s: float) -> None:
        nonlocal phase, tick
        if jk2.jobs[CLEAN].queued:
            _done(jk2, CLEAN, 2.0)
        elif phase == "init" and jk2.jobs[fs_trig].queued:
            _done(jk2, fs_trig, 3.0)
            [_done(jk2, j, 15.0) for j in (*fs_src, *fs_bins[:3])]
            [jk2.set_job_state(j, running=True, last_build_number=1) for j in fs_w3]
            phase = "reboot"
        elif phase == "reboot":
            tick += 1
            if tick == 1:
                jk2.error = bc.JenkinsEndpointBlockedError("HTTP 503")
            elif tick == 2:
                jk2.error, jk2.quieting_down = None, True
                [_done(jk2, j, 20.0, ok=False) for j in fs_w3]
            else:
                jk2.quieting_down, phase = False, "done"

    jk2 = FakeJenkinsAdapter(jobs=jobs)
    res = to.monitor_s2(
        bc.DeadlineContext.from_timeout(300.0, FakeClock(on_sleep=_s2_tick)),
        jk2,
        topology=tc.TopologySelection.POC_FS,
        trigger_restart=True,
        auto_cancel_quiet_down=True,
        poll_seconds=10.0,
        artifact_store=store2,
        output_fn=lambda _: None,
    )
    assert ("invoke_job", fs_trig, {"args": "--missing-only"}) in jk2.calls
    assert ("restart_controller",) in jk2.calls and ("cancel_quiet_down",) in jk2.calls
    assert (res.topology, res.in_flight_survived, res.resumed_after_restart_count) == (
        "poc_fs",
        0,
        0,
    )
    assert (
        res.queued_or_downstream_completed,
        res.observed_start_quiet_mode,
        res.sync_succeeded,
    ) == (
        3,
        True,
        False,
    )
    assert (
        res.quiet_down_seconds == approx(10.0)
        and len(store2.read_jsonl("s2_reboot_results.jsonl")) == 1
    )


def test_monitor_s2_poc_pipe_waits_for_agent_execution_and_timestamped_resume() -> None:
    jobs = [*tc.expected_poc_job_names(tc.TopologySelection.POC_PIPE), NON_POC]
    pp_src, pp_bins, pp_sync, pp_trig = jobs[:13], jobs[13:26], jobs[27], jobs[28]
    phase, wait_ticks, reboot_ticks, out = "init", 0, 0, []

    def _tick(_s: float) -> None:
        nonlocal phase, wait_ticks, reboot_ticks
        if jk.jobs[CLEAN].queued:
            _done(jk, CLEAN, 2.0)
        elif phase == "init" and jk.jobs[pp_trig].queued:
            jk.queue_items = [q for q in jk.queue_items if q.job_name != pp_trig]
            [_done(jk, j, 15.0) for j in (*pp_src, *pp_bins[:3])]
            for j in WAVE_3:
                jk.set_job_state(j, running=True, last_build_number=1)
                jk.consoles[(j, 1)] = "Still waiting to schedule task\n"
            jk.set_job_state(pp_trig, running=True, last_build_number=1)
            phase = "queued_node"
        elif phase == "queued_node":
            wait_ticks += 1
            assert ("restart_controller",) not in jk.calls
            if wait_ticks >= 2:
                for j in WAVE_3:
                    jk.consoles[(j, 1)] = "Running on agent\n# BEGIN SECTION: Build Dockerfile\n"
                phase = "reboot"
        elif phase == "reboot":
            reboot_ticks += 1
            if reboot_ticks == 1:
                jk.error = bc.JenkinsEndpointBlockedError("HTTP 503")
            elif reboot_ticks == 2:
                jk.error, jk.quieting_down = None, True
            else:
                jk.quieting_down, phase = False, "done"
                for j in WAVE_3:
                    jk.consoles[(j, 1)] += (
                        "Resuming build at Thu Dec 03 07:05:20 PST 2026 after Jenkins restart\n"
                    )
                    _done(jk, j, 60.0)
                [_done(jk, j, 25.0) for j in pp_bins if j not in jk.builds]
                (_done(jk, pp_sync, 4.0), _done(jk, pp_trig, 180.0))

    jk = FakeJenkinsAdapter(jobs=jobs)
    res = to.monitor_s2(
        bc.DeadlineContext.from_timeout(600.0, FakeClock(on_sleep=_tick)),
        jk,
        topology=tc.TopologySelection.POC_PIPE,
        trigger_restart=True,
        auto_cancel_quiet_down=True,
        poll_seconds=10.0,
        output_fn=out.append,
    )
    assert wait_ticks == 2 and ("restart_controller",) in jk.calls
    assert any("executing inside durable-task on buildagent" in line for line in out)
    assert (res.in_flight_survived, res.resumed_after_restart_count, res.sync_succeeded) == (
        3,
        3,
        True,
    )
