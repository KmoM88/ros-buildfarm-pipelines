"""Scenario S1 steady-state A/B campaign and S2 coordinated reboot monitor flows."""

import contextlib
from collections.abc import Callable, Mapping, Sequence
from statistics import fmean
from typing import Any

from buildfarm_tools import adapters as adp
from buildfarm_tools import core as bc
from testfarm_stage import core as tc
from testfarm_stage.orchestration.cleanup_flow import clean_slice_apt

RESUME_MARKER = "Resuming build after Jenkins restart"
AGENT_EXEC_MARKER = "# BEGIN SECTION: Build Dockerfile"
WAVE_3_PKGS = ("rcutils", "rmw_implementation_cmake", "rosidl_typesupport_interface")
_PUB_KEYS = ("upload artifact", "import package", "import-package")
_ok = lambda r: r.status.upper() == "SUCCESS"
type StrSeq = Sequence[str]


def _executing_on_agent(jk: adp.JenkinsPort, job: str, num: int) -> bool:
    if num <= 0:
        return False
    with contextlib.suppress(bc.JenkinsOperationError):
        return AGENT_EXEC_MARKER in jk.get_build_console(job, num)
    return False


def _poll_jobs(jk: adp.JenkinsPort, jobs: StrSeq) -> tuple[dict[str, adp.JobState], bool]:
    qn, st = {q.job_name for q in jk.get_queue_items()}, {j: jk.get_job_state(j) for j in jobs}
    return st, any(j in qn or s.queued or s.running for j, s in st.items())


def _safe_rec(jk: adp.JenkinsPort, job: str, num: int) -> bc.BuildRecord | None:
    with contextlib.suppress(bc.JenkinsOperationError):
        return jk.get_build_record(job, num) if num > 0 else None
    return None


def _baselines(
    ctx: bc.DeadlineContext, jk: adp.JenkinsPort, jobs: StrSeq, pair: tuple[str, str] | None = None
) -> dict[str, int]:
    ctx.check()
    st = {j: jk.get_job_state(j) for j in jobs}
    if pair is None:
        return {j: (s.last_build_number or 0) for j, s in st.items()}
    ts = st[pair[0]]
    tr = _safe_rec(jk, pair[0], ts.last_build_number or 0) if ts.running else None
    t0 = tr.started_at_epoch if tr else 0.0
    in_w = lambda r: bool(r and (r.started_at_epoch >= t0 if t0 > 0 else _ok(r)))
    hit = lambda j, s, n: n > 0 and (s.running or (j not in pair and in_w(_safe_rec(jk, j, n))))
    return {j: max(0, (n := s.last_build_number or 0) - int(hit(j, s, n))) for j, s in st.items()}


def _new_recs(jk: adp.JenkinsPort, job: str, base_n: int) -> list[bc.BuildRecord]:
    if (last := jk.get_job_state(job).last_build_number or 0) <= base_n:
        return []
    raw = sorted(n for n in jk.get_recent_build_numbers(job, None) if n > base_n)
    nums = raw or range(base_n + 1, last + 1)
    return [r for n in nums if (r := jk.get_build_record(job, n)).status.upper() != "RUNNING"]


def _ok_count(jk: adp.JenkinsPort, jobs: StrSeq, base: Mapping[str, int]) -> int:
    return sum(any(map(_ok, _new_recs(jk, j, base[j]))) for j in jobs)


def _trigger_and_wait(
    ctx: bc.DeadlineContext, jk: adp.JenkinsPort, job: str, tracked: StrSeq, **kw: Any
) -> None:
    url_base, poll_s, out_fn = kw["jenkins_url"], kw["poll_seconds"], kw["output_fn"]
    prev = jk.get_job_state(job).last_build_number or 0
    (ctx.check(), jk.invoke_job(job, params=kw.get("params")))
    out_fn(f"Triggered {job}: {tc.format_job_url(url_base, job)}")
    while True:
        ctx.check()
        states, busy = _poll_jobs(jk, tracked)
        n = states[job].last_build_number or 0
        if n > prev and not busy and (r := jk.get_build_record(job, n)).status.upper() != "RUNNING":
            break
        ctx.sleep(poll_s)
    url = tc.format_build_url(url_base, job, r.build_number)
    out_fn(f"Settled {job} #{r.build_number} ({r.status}): {url}")
    if not _ok(r):
        raise bc.JenkinsOperationError(f"{job} #{r.build_number} failed ({r.status}): {url}")


def _summarize_wave(
    mode: tc.TopologySelection, recs: Sequence[bc.BuildRecord], all_j: StrSeq, wall_s: float
) -> tc.StageWaveSummary:
    src_j, bin_j, imp_j = all_j[:13], all_j[13:26], all_j[26]
    by_j: dict[str, list[bc.BuildRecord]] = {j: [] for j in (*src_j, *bin_j)}
    [by_j[r.job_name].append(r) for r in recs if r.job_name in by_j]
    pkg_recs = [r for jr in by_j.values() for r in jr]
    bin_recs = [r for j in bin_j for r in by_j[j]]
    dup = sum(len(jr) - int(any(map(_ok, jr))) for jr in by_j.values() if jr)
    ws = bc.summarize_wave(
        [r for r in bin_recs if _ok(r)] or bin_recs, mode.value, bc.DockerMode.BASELINE
    )
    imp_d = [max(0.0, r.duration_seconds) for r in recs if r.job_name == imp_j]
    avg = lambda v: float(fmean(v)) if v else 0.0
    avg_imp = avg(imp_d)
    pub_d: list[float] = []
    for r in [r for r in pkg_recs if _ok(r)] or pkg_recs:
        low_s = [(s.name.lower(), max(0.0, s.duration_seconds)) for s in r.sections]
        pub = [d for n, d in low_s if any(k in n for k in _PUB_KEYS)]
        non_pub = sum(d for n, d in low_s if not any(k in n for k in _PUB_KEYS))
        has_imp = any("import" in n for n, _ in low_s)
        if pub:
            pub_d.append(sum(pub) if has_imp else sum(pub) + avg_imp)
        else:
            pub_d.append(max(0.0, r.duration_seconds - non_pub))
    ok_b = sum(any(map(_ok, by_j[j])) for j in bin_j)
    m1 = (ws.mean_docker_build_1_seconds, ws.mean_task_gen_seconds, ws.mean_docker_build_2_seconds)
    head = (f"s1-{mode.value}", mode.value, len(bin_j), ok_b, len(pkg_recs), dup, wall_s)
    return tc.StageWaveSummary(*head, *m1, ws.mean_compile_seconds, avg_imp, avg(pub_d))


def _run_campaign(
    ctx: bc.DeadlineContext, jk: adp.JenkinsPort, mode: tc.TopologySelection, **kw: Any
) -> tuple[tc.StageWaveSummary, list[bc.BuildRecord]]:
    all_j = tc.expected_poc_job_names(mode, include_clean_job=False)
    src_j, bin_j, sync_j, trig_j = all_j[:13], all_j[13:26], all_j[27], all_j[28]
    base, url_b = _baselines(ctx, jk, all_j), kw["jenkins_url"]
    for v in tc.expected_poc_view_names(mode):
        kw["output_fn"](f"Campaign {mode.value} view {v}: {tc.format_view_url(url_b, v)}")
    t0, is_fs = ctx.clock.monotonic(), mode is tc.TopologySelection.POC_FS
    tp = {"args": "--missing-only"} if is_fs else None
    for _ in range(3 if is_fs else 1):
        _trigger_and_wait(ctx, jk, trig_j, all_j, params=tp, **kw)
        if _ok_count(jk, bin_j, base) >= len(bin_j):
            break
    ok_b, ok_sync = _ok_count(jk, bin_j, base), _ok_count(jk, (sync_j,), base)
    if is_fs:
        if ok_b < len(bin_j):
            raise bc.JenkinsOperationError(f"poc_fs binary cascade incomplete: {ok_b}/{len(bin_j)}")
        if (jk.get_job_state(sync_j).last_build_number or 0) <= base[sync_j]:
            _trigger_and_wait(ctx, jk, sync_j, all_j, **kw)
        elif ok_sync < 1:
            raise bc.JenkinsOperationError(f"{sync_j} did not succeed")
    elif (ok_s := _ok_count(jk, src_j, base)) < len(src_j) or ok_b < len(bin_j) or ok_sync < 1:
        raise bc.JenkinsOperationError(f"poc_pipe incomplete: s={ok_s}, b={ok_b}, sync={ok_sync}")
    ctx.check()
    recs = [r for j in all_j for r in _new_recs(jk, j, base[j])]
    return _summarize_wave(mode, recs, all_j, max(0.0, ctx.clock.monotonic() - t0)), recs


def run_s1(
    ctx: bc.DeadlineContext,
    jenkins: adp.JenkinsPort,
    *,
    topology: tc.TopologySelection = tc.TopologySelection.BOTH,
    jenkins_url: str = tc.CANONICAL_TESTFARM_JENKINS_URL,
    poll_seconds: float = 10.0,
    artifact_store: adp.ArtifactStorePort | None = None,
    output_fn: Callable[[str], None] = print,
) -> tuple[tc.StageWaveSummary, ...]:
    if poll_seconds <= 0:
        raise ValueError(f"poll_seconds must be > 0, got {poll_seconds}")
    mode = tc.TopologySelection(topology)
    modes = (
        (tc.TopologySelection.POC_FS, tc.TopologySelection.POC_PIPE)
        if mode is tc.TopologySelection.BOTH
        else (mode,)
    )
    kw = {"jenkins_url": jenkins_url, "poll_seconds": poll_seconds, "output_fn": output_fn}
    sums: list[tc.StageWaveSummary] = []
    recs: list[bc.BuildRecord] = []
    for m in modes:
        clean_slice_apt(ctx, jenkins, **kw)
        s, r = _run_campaign(ctx, jenkins, m, **kw)
        sums.append(s)
        recs.extend(r)
    if artifact_store is not None:
        [artifact_store.append_jsonl("s1_waves.jsonl", s) for s in sums]
        [artifact_store.append_jsonl("s1_builds.jsonl", r) for r in recs]
    return tuple(sums)


def monitor_s2(
    ctx: bc.DeadlineContext,
    jenkins: adp.JenkinsPort,
    *,
    topology: tc.TopologySelection = tc.TopologySelection.POC_PIPE,
    target_wave: str = "binary-wave-3",
    trigger_wave: bool = True,
    clean_before_trigger: bool = True,
    trigger_restart: bool = False,
    auto_cancel_quiet_down: bool = False,
    jenkins_url: str = tc.CANONICAL_TESTFARM_JENKINS_URL,
    poll_seconds: float = 10.0,
    artifact_store: adp.ArtifactStorePort | None = None,
    output_fn: Callable[[str], None] = print,
) -> tc.RebootSurvivalResult:
    mode = tc.TopologySelection(topology)
    if mode is tc.TopologySelection.BOTH:
        raise ValueError("monitor_s2 requires a single topology ('poc_fs' or 'poc_pipe')")
    if poll_seconds <= 0 or target_wave not in {"sourcedeb", "binary-wave-3"}:
        raise ValueError(f"Invalid monitor_s2 args: poll={poll_seconds}, wave={target_wave!r}")
    all_j = tc.expected_poc_job_names(mode, include_clean_job=False)
    src_j, bin_j, sync_j, trig_j = all_j[:13], all_j[13:26], all_j[27], all_j[28]
    w3_j = tuple(f"Lbin_{mode.value}_uR64__{p}__ubuntu_resolute_amd64__binary" for p in WAVE_3_PKGS)
    targets, pkg_j = (src_j if target_wave == "sourcedeb" else w3_j), (*src_j, *bin_j)
    kw = {"jenkins_url": jenkins_url, "poll_seconds": poll_seconds, "output_fn": output_fn}
    (clean_slice_apt(ctx, jenkins, **kw) if trigger_wave and clean_before_trigger else None)
    base = _baselines(ctx, jenkins, all_j, None if trigger_wave else (trig_j, sync_j))
    for v in tc.expected_poc_view_names(mode):
        output_fn(f"S2 {mode.value} view {v}: {tc.format_view_url(jenkins_url, v)}")
    if trigger_wave:
        tp = {"args": "--missing-only"} if mode is tc.TopologySelection.POC_FS else None
        (ctx.check(), jenkins.invoke_job(trig_j, params=tp))
        output_fn(f"Triggered {trig_j}: {tc.format_job_url(jenkins_url, trig_j)}")
    wait_agent = mode is tc.TopologySelection.POC_PIPE and trigger_restart
    ready_fn = lambda st: [
        j
        for j in targets
        if st[j].running
        and (not wait_agent or _executing_on_agent(jenkins, j, st[j].last_build_number or 0))
    ]
    while True:
        ctx.check()
        states, busy = _poll_jobs(jenkins, all_j)
        if ready := ready_fn(states):
            if trigger_restart and len(ready) < len(targets):
                ctx.sleep(poll_seconds)
                st2, _ = _poll_jobs(jenkins, all_j)
                if ready2 := ready_fn(st2):
                    states, ready = st2, ready2
            if wait_agent:
                output_fn(
                    f"Confirmed {len(ready)}/{len(targets)} {target_wave} build(s) "
                    "executing inside durable-task on buildagent"
                )
            break
        if (states[trig_j].last_build_number or 0) > base[trig_j] and not busy:
            raise bc.JenkinsOperationError(f"Wave settled before {target_wave} became active")
        ctx.sleep(poll_seconds)
    in_fl = {j: states[j].last_build_number or base[j] + 1 for j in pkg_j if states[j].running}
    urls = {j: tc.format_build_url(jenkins_url, j, n) for j, n in in_fl.items()}
    [output_fn(f"In-flight ({target_wave}) {j}: {u}") for j, u in urls.items()]
    snap = {"topology": mode.value, "wave": target_wave, "in_flight": in_fl, "urls": urls}
    (artifact_store.write_json("s2_pre_reboot_snapshot.json", snap) if artifact_store else None)
    if trigger_restart:
        output_fn(f"Triggering Jenkins /restart via jenkinsapi ({len(in_fl)} builds in-flight)...")
        jenkins.restart_controller()
    else:
        output_fn(f"READY FOR COORDINATED JENKINS RESTART ({len(in_fl)} builds in-flight)")
    down_s, quiet_s, obs_quiet, idle_streak = 0.0, 0.0, False, 0
    dt = lambda t: (ctx.sleep(poll_seconds), max(0.0, ctx.clock.monotonic() - t))[1]
    while True:
        ctx.check()
        try:
            quieting, (states, busy) = jenkins.is_quieting_down(), _poll_jobs(jenkins, all_j)
        except (bc.JenkinsEndpointBlockedError, bc.JenkinsOperationError, OSError) as exc:
            output_fn(f"Controller unreachable during S2 reboot ({exc}); backing off...")
            down_s += dt(ctx.clock.monotonic())
            idle_streak = 0
            continue
        obs_quiet = obs_quiet or quieting
        if quieting and auto_cancel_quiet_down:
            quiet_s += dt(ctx.clock.monotonic())
            output_fn("Detected 03-start-quiet mode; cancelling quiet-down via jenkinsapi...")
            with contextlib.suppress(
                bc.JenkinsEndpointBlockedError, bc.JenkinsOperationError, OSError
            ):
                jenkins.cancel_quiet_down()
            idle_streak = 0
            continue
        trig_ok = (states[trig_j].last_build_number or 0) > base[trig_j] or not trigger_wave
        restarted = (not trigger_restart) or down_s > 0.0 or obs_quiet
        if not quieting and restarted and trig_ok and not busy:
            idle_streak += 1
            if idle_streak >= (2 if trigger_restart else 1):
                break
        else:
            idle_streak = 0
        quiet_s += dt(ctx.clock.monotonic()) * quieting
    ctx.check()
    recs = [r for j in all_j for r in _new_recs(jenkins, j, base[j])]
    survived = resumed = 0
    for j, n in in_fl.items():
        if (r := _safe_rec(jenkins, j, n)) is not None:
            survived += int(_ok(r))
            with contextlib.suppress(bc.JenkinsOperationError):
                c = "" if r.resumed_after_restart else jenkins.get_build_console(j, n)
                resumed += int(r.resumed_after_restart or bc.has_resumed_after_restart(c))
    ok_b, sync_ok = _ok_count(jenkins, bin_j, base), _ok_count(jenkins, (sync_j,), base) >= 1
    tail = (survived, resumed, ok_b, down_s, obs_quiet, quiet_s, sync_ok)
    res = tc.RebootSurvivalResult(mode.value, target_wave, tuple(in_fl), *tail)
    if artifact_store is not None:
        artifact_store.append_jsonl("s2_reboot_results.jsonl", res)
        [artifact_store.append_jsonl("s2_builds.jsonl", r) for r in recs]
    output_fn(
        f"S2 {mode.value} settled: survived={survived}/{len(in_fl)}, "
        f"resumed={resumed}, bin={ok_b}/{len(bin_j)}, sync={sync_ok}"
    )
    if mode is tc.TopologySelection.POC_PIPE and (ok_b < len(bin_j) or not sync_ok):
        raise bc.JenkinsOperationError(f"S2 incomplete: bin={ok_b}/{len(bin_j)}, sync={sync_ok}")
    return res
