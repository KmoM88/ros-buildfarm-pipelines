"""Scenario S1 steady-state A/B campaign and S2 coordinated reboot monitor flows."""

from collections.abc import Callable, Mapping, Sequence
from statistics import fmean
from typing import Any

from buildfarm_tools.adapters.artifact_store import ArtifactStorePort
from buildfarm_tools.adapters.jenkins_adapter import JenkinsPort, JobState
from buildfarm_tools.core.deadline import DeadlineContext
from buildfarm_tools.core.errors import JenkinsEndpointBlockedError, JenkinsOperationError
from buildfarm_tools.core.metrics_math import _per_record_totals
from buildfarm_tools.core.models import BuildRecord
from testfarm_stage.core import naming_policy as np
from testfarm_stage.core.models import RebootSurvivalResult, StageWaveSummary, TopologySelection
from testfarm_stage.orchestration.cleanup_flow import clean_slice_apt

RESUME_MARKER = "Resuming build after Jenkins restart"
WAVE_3_PKGS = ("rcutils", "rmw_implementation_cmake", "rosidl_typesupport_interface")
_PUB_KEYS = ("upload artifact", "import package", "import-package")
type Ctx = DeadlineContext
type StrSeq = Sequence[str]
type TopoJobs = tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], str, str, str]


def _topology_jobs(mode: TopologySelection) -> TopoJobs:
    j = np.expected_poc_job_names(mode, include_clean_job=False)
    return j, j[:13], j[13:26], j[26], j[27], j[28]


def _poll_jobs(jk: JenkinsPort, jobs: StrSeq) -> tuple[dict[str, JobState], bool]:
    job_set = set(jobs)
    queued = {q.job_name for q in jk.get_queue_items() if q.job_name in job_set}
    states = {j: jk.get_job_state(j) for j in jobs}
    return states, bool(queued) or any(s.queued or s.running for s in states.values())


def _baselines(ctx: Ctx, jk: JenkinsPort, jobs: StrSeq, sub_run: bool = False) -> dict[str, int]:
    ctx.check()
    adj = lambda s: max(0, (n := s.last_build_number or 0) - int(sub_run and s.running and n > 0))
    return {j: adj(jk.get_job_state(j)) for j in jobs}


def _new_recs(jk: JenkinsPort, job: str, base_n: int) -> list[BuildRecord]:
    if (last := jk.get_job_state(job).last_build_number or 0) <= base_n:
        return []
    raw = sorted(n for n in jk.get_recent_build_numbers(job, None) if n > base_n)
    nums = raw or range(base_n + 1, last + 1)
    return [r for n in nums if (r := jk.get_build_record(job, n)).status.upper() != "RUNNING"]


def _ok_count(jk: JenkinsPort, jobs: StrSeq, base: Mapping[str, int]) -> int:
    return sum(any(r.status.upper() == "SUCCESS" for r in _new_recs(jk, j, base[j])) for j in jobs)


def _trigger_and_wait(ctx: Ctx, jk: JenkinsPort, job: str, tracked: StrSeq, **kw: Any) -> None:
    url_base, poll_s, out_fn = kw["jenkins_url"], kw["poll_seconds"], kw["output_fn"]
    prev = jk.get_job_state(job).last_build_number or 0
    (ctx.check(), jk.invoke_job(job))
    out_fn(f"Triggered {job}: {np.format_job_url(url_base, job)}")
    while True:
        ctx.check()
        states, busy = _poll_jobs(jk, tracked)
        num = states[job].last_build_number or 0
        if num > prev and not busy and (rec := jk.get_build_record(job, num)).status != "RUNNING":
            break
        ctx.sleep(poll_s)
    url = np.format_build_url(url_base, job, rec.build_number)
    out_fn(f"Settled {job} #{rec.build_number} ({rec.status}): {url}")
    if rec.status.upper() != "SUCCESS":
        raise JenkinsOperationError(f"{job} #{rec.build_number} failed ({rec.status}): {url}")


def _summarize_wave(
    mode: TopologySelection, recs: Sequence[BuildRecord], jobs: TopoJobs, wall_s: float
) -> StageWaveSummary:
    _, src_j, bin_j, imp_j, _, _ = jobs
    by_j: dict[str, list[BuildRecord]] = {j: [] for j in (*src_j, *bin_j)}
    for r in recs:
        if r.job_name in by_j:
            by_j[r.job_name].append(r)
    pkg_recs = [r for jr in by_j.values() for r in jr]
    bin_recs = [r for j in bin_j for r in by_j[j]]
    is_ok = lambda r: r.status.upper() == "SUCCESS"
    dup = sum(len(jr) - int(any(map(is_ok, jr))) for jr in by_j.values() if jr)
    bkt = _per_record_totals([r for r in bin_recs if is_ok(r)] or bin_recs)
    pub_d: list[float] = []
    for r in [r for r in pkg_recs if is_ok(r)] or pkg_recs:
        low_s = [(s.name.lower(), max(0.0, s.duration_seconds)) for s in r.sections]
        pub = [d for n, d in low_s if any(k in n for k in _PUB_KEYS)]
        pub_d.append(sum(pub) if pub else max(0.0, r.duration_seconds - sum(d for _, d in low_s)))
    imp_d = [max(0.0, r.duration_seconds) for r in recs if r.job_name == imp_j]
    ok_b = sum(any(map(is_ok, by_j[j])) for j in bin_j)
    avg = lambda v: float(fmean(v)) if v else 0.0
    phases = ("docker_build_1", "task_gen", "docker_build_2", "compile")
    head = (f"s1-{mode.value}", mode.value, len(bin_j), ok_b, len(pkg_recs), dup, wall_s)
    return StageWaveSummary(*head, *(avg(bkt[p]) for p in phases), avg(imp_d), avg(pub_d))


def _run_campaign(
    ctx: Ctx, jk: JenkinsPort, mode: TopologySelection, **kw: Any
) -> tuple[StageWaveSummary, list[BuildRecord]]:
    jobs = _topology_jobs(mode)
    all_j, src_j, bin_j, _, sync_j, trig_j = jobs
    base, url_b = _baselines(ctx, jk, all_j), kw["jenkins_url"]
    for v in np.expected_poc_view_names(mode):
        kw["output_fn"](f"Campaign {mode.value} view {v}: {np.format_view_url(url_b, v)}")
    t0 = ctx.clock.monotonic()
    for _ in range(3 if mode is TopologySelection.POC_FS else 1):
        _trigger_and_wait(ctx, jk, trig_j, all_j, **kw)
        if _ok_count(jk, bin_j, base) >= len(bin_j):
            break
    ok_b, ok_sync = _ok_count(jk, bin_j, base), _ok_count(jk, (sync_j,), base)
    if mode is TopologySelection.POC_FS:
        if ok_b < len(bin_j):
            raise JenkinsOperationError(f"poc_fs binary cascade incomplete: {ok_b}/{len(bin_j)}")
        if (jk.get_job_state(sync_j).last_build_number or 0) <= base[sync_j]:
            _trigger_and_wait(ctx, jk, sync_j, all_j, **kw)
        elif ok_sync < 1:
            raise JenkinsOperationError(f"{sync_j} did not succeed")
    elif _ok_count(jk, src_j, base) < len(src_j) or ok_b < len(bin_j) or ok_sync < 1:
        raise JenkinsOperationError(f"poc_pipe incomplete: bin={ok_b}/{len(bin_j)}")
    recs = [r for j in all_j for r in _new_recs(jk, j, base[j])]
    return _summarize_wave(mode, recs, jobs, max(0.0, ctx.clock.monotonic() - t0)), recs


def run_s1(
    ctx: DeadlineContext,
    jenkins: JenkinsPort,
    *,
    jenkins_url: str = np.CANONICAL_TESTFARM_JENKINS_URL,
    poll_seconds: float = 10.0,
    artifact_store: ArtifactStorePort | None = None,
    output_fn: Callable[[str], None] = print,
) -> tuple[StageWaveSummary, StageWaveSummary]:
    if poll_seconds <= 0:
        raise ValueError(f"poll_seconds must be > 0, got {poll_seconds}")
    kw = {"jenkins_url": jenkins_url, "poll_seconds": poll_seconds, "output_fn": output_fn}
    clean_slice_apt(ctx, jenkins, **kw)
    fs_sum, fs_recs = _run_campaign(ctx, jenkins, TopologySelection.POC_FS, **kw)
    clean_slice_apt(ctx, jenkins, **kw)
    pp_sum, pp_recs = _run_campaign(ctx, jenkins, TopologySelection.POC_PIPE, **kw)
    if artifact_store is not None:
        for s in (fs_sum, pp_sum):
            artifact_store.append_jsonl("s1_waves.jsonl", s)
        for r in (*fs_recs, *pp_recs):
            artifact_store.append_jsonl("s1_builds.jsonl", r)
    return fs_sum, pp_sum


def monitor_s2(
    ctx: DeadlineContext,
    jenkins: JenkinsPort,
    *,
    target_wave: str = "binary-wave-3",
    trigger_wave: bool = True,
    clean_before_trigger: bool = True,
    jenkins_url: str = np.CANONICAL_TESTFARM_JENKINS_URL,
    poll_seconds: float = 10.0,
    artifact_store: ArtifactStorePort | None = None,
    output_fn: Callable[[str], None] = print,
) -> RebootSurvivalResult:
    if poll_seconds <= 0 or target_wave not in {"sourcedeb", "binary-wave-3"}:
        raise ValueError(f"Invalid monitor_s2 args: poll={poll_seconds}, wave={target_wave!r}")
    pp_m = TopologySelection.POC_PIPE
    all_j, src_j, bin_j, _, sync_j, trig_j = _topology_jobs(pp_m)
    w3_j = tuple(f"Lbin_poc_pipe_uR64__{p}__ubuntu_resolute_amd64__binary" for p in WAVE_3_PKGS)
    targets, pkg_j = (src_j if target_wave == "sourcedeb" else w3_j), (*src_j, *bin_j)
    if trigger_wave and clean_before_trigger:
        clean_slice_apt(
            ctx, jenkins, jenkins_url=jenkins_url, poll_seconds=poll_seconds, output_fn=output_fn
        )
    base = _baselines(ctx, jenkins, all_j, sub_run=not trigger_wave)
    for v in np.expected_poc_view_names(pp_m):
        output_fn(f"S2 poc_pipe view {v}: {np.format_view_url(jenkins_url, v)}")
    if trigger_wave:
        (ctx.check(), jenkins.invoke_job(trig_j))
        output_fn(f"Triggered {trig_j}: {np.format_job_url(jenkins_url, trig_j)}")
    while True:
        ctx.check()
        states, busy = _poll_jobs(jenkins, all_j)
        if any(states[j].running for j in targets):
            break
        if (states[trig_j].last_build_number or 0) > base[trig_j] and not busy:
            raise JenkinsOperationError(f"Wave settled before {target_wave} became active")
        ctx.sleep(poll_seconds)

    in_fl = {j: states[j].last_build_number or base[j] + 1 for j in pkg_j if states[j].running}
    urls = {j: np.format_build_url(jenkins_url, j, n) for j, n in in_fl.items()}
    for j, u in urls.items():
        output_fn(f"In-flight ({target_wave}) {j}: {u}")
    output_fn(f"READY FOR COORDINATED JENKINS RESTART ({len(in_fl)} builds in-flight)")
    if artifact_store is not None:
        snap = {"topology": pp_m.value, "wave": target_wave, "in_flight": in_fl, "urls": urls}
        artifact_store.write_json("s2_pre_reboot_snapshot.json", snap)

    down_s, quiet_s, obs_quiet = 0.0, 0.0, False
    while True:
        ctx.check()
        try:
            quieting, (states, busy) = jenkins.is_quieting_down(), _poll_jobs(jenkins, all_j)
        except (JenkinsEndpointBlockedError, JenkinsOperationError, OSError) as exc:
            output_fn(f"Controller unreachable during S2 reboot ({exc}); backing off...")
            t0 = ctx.clock.monotonic()
            ctx.sleep(poll_seconds)
            down_s += max(0.0, ctx.clock.monotonic() - t0)
            continue
        obs_quiet = obs_quiet or quieting
        trig_ok = (states[trig_j].last_build_number or 0) > base[trig_j] or not trigger_wave
        if trig_ok and not busy:
            break
        t0 = ctx.clock.monotonic()
        ctx.sleep(poll_seconds)
        quiet_s += max(0.0, ctx.clock.monotonic() - t0) if quieting else 0.0

    recs = [r for j in all_j for r in _new_recs(jenkins, j, base[j])]
    survived = resumed = 0
    for j, n in in_fl.items():
        rec = jenkins.get_build_record(j, n)
        survived += int(rec.status.upper() == "SUCCESS")
        resumed += int(
            rec.resumed_after_restart or RESUME_MARKER in jenkins.get_build_console(j, n)
        )
    ok_b, sync_ok = _ok_count(jenkins, bin_j, base), _ok_count(jenkins, (sync_j,), base) >= 1
    tail = (survived, resumed, ok_b, down_s, obs_quiet, quiet_s, sync_ok)
    res = RebootSurvivalResult(pp_m.value, target_wave, tuple(in_fl), *tail)
    if artifact_store is not None:
        artifact_store.append_jsonl("s2_reboot_results.jsonl", res)
        for r in recs:
            artifact_store.append_jsonl("s2_builds.jsonl", r)
    if ok_b < len(bin_j) or not sync_ok:
        raise JenkinsOperationError(f"S2 incomplete: bin={ok_b}/{len(bin_j)}, sync={sync_ok}")
    return res
