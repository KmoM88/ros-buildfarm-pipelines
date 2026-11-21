"""Automated Scenarios S1-S4 steady-state, controller chaos, and storage reclamation runner."""

import contextlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from buildfarm_tools.orchestration import bootstrap_flow as bf
from buildfarm_tools.orchestration import storage_manager as sm

type Ctx = core.DeadlineContext
type OptJobs = Sequence[str] | None
type IntMap = Mapping[str, int]
type WaveSpec = tuple[list[str], list[str], dict[str, int]]
type RecList = list[core.BuildRecord]
type DrainRes = tuple[RecList, RecList, int]
type ChaosRes = core.ChaosScenarioResult
type SnapPair = tuple[core.StorageSnapshot, core.StorageSnapshot]

WAVES_ARTIFACT, BUILDS_ARTIFACT = "waves.jsonl", "builds.jsonl"
CHAOS_RESULTS_ARTIFACT, PREPARE_BASE_IMAGES_JOB = "chaos_results.jsonl", "Lrel_prepare-base-images"
PIPELINE_WAVE_JOB, TRIGGER_JOBS_JOB = "Lrel_pipeline-trigger-wave", "Lrel_trigger-jobs"
SYNC_TESTING_JOB = "Lrel_sync-packages-to-testing_resolute_amd64"
DEFAULT_BASE_OVERRIDE = "registry:5000/ros-buildfarm/binarydeb-base-lyrical-amd64"
_REV_TRIG = core.OrchestrationMode.REVERSE_TRIGGER
_WAVE_ORCH = core.OrchestrationMode.WAVE_ORCHESTRATOR
_PREBAKED_MODES = frozenset(
    {
        core.DockerMode.SHARED_GENERATOR_AND_BASE,
        core.DockerMode.BUILDKIT_APT_CACHE,
        core.DockerMode.EPHEMERAL_RUN,
        core.DockerMode.AMENT_BASE,
    }
)


def _matches_pkg(job: str, prefix: str, pkg: str) -> bool:
    return job == f"{prefix}{pkg}" or job.startswith(f"{prefix}{pkg}__")


@dataclass(frozen=True)
class ExperimentConfig:
    pipeline_jobs: bool = False
    orchestration_mode: core.OrchestrationMode = _REV_TRIG
    docker_mode: core.DockerMode = core.DockerMode.BASELINE
    label: str = ""
    min_running: int = 2
    min_queued: int = 3
    reconfigure: bool = True
    package_names: tuple[str, ...] = core.TIER_1A_PACKAGES

    def __post_init__(self) -> None:
        bad_mode = not self.pipeline_jobs and self.orchestration_mode != _REV_TRIG
        if self.min_running < 1 or self.min_queued < 0 or bad_mode:
            raise ValueError("Invalid ExperimentConfig thresholds or Freestyle orchestration mode")

    def resolved_label(self) -> str:
        mode_lbl = f"option-a-{self.orchestration_mode.value}-{self.docker_mode.value}"
        return self.label or (mode_lbl if self.pipeline_jobs else "freestyle")

    def to_bootstrap_options(self) -> bf.BootstrapOptions:
        pre = self.pipeline_jobs and self.docker_mode in _PREBAKED_MODES
        dm = self.docker_mode if self.pipeline_jobs else core.DockerMode.BASELINE
        ovr = DEFAULT_BASE_OVERRIDE if pre else None
        return bf.BootstrapOptions(self.pipeline_jobs, self.orchestration_mode, dm, ovr, pre)


@dataclass
class ExperimentRunner:
    jenkins: adp.JenkinsPort
    docker: adp.DockerPort
    reprepro: adp.RepreproPort
    storage: sm.StorageManager
    artifact_store: adp.ArtifactStorePort
    bootstrap: bf.BootstrapFlow | None = None
    poll_interval_seconds: float = 2.0
    _exported_keys: set[tuple[str, int]] = field(default_factory=set, init=False, repr=False)

    def _poll(self, jobs: Sequence[str]) -> tuple[dict[str, adp.JobState], set[str], bool]:
        live = set(self.jenkins.list_job_names())
        qn = {q.job_name for q in self.jenkins.get_queue_items()}
        st = {j: self.jenkins.get_job_state(j) for j in jobs if j in live}
        return st, qn, any(j in qn or s.running or s.queued for j, s in st.items())

    def _export_completed(self, jobs: OptJobs = None, base: IntMap | None = None) -> RecList:
        out: RecList = []
        live = sorted(self.jenkins.list_job_names())
        live_set = set(live)
        for j in live if jobs is None else (name for name in jobs if name in live_set):
            for n in sorted(self.jenkins.get_recent_build_numbers(j, None)):
                if n <= (base or {}).get(j, 0):
                    continue
                if (r := self.jenkins.get_build_record(j, n)).status != "RUNNING":
                    if (j, n) not in self._exported_keys:
                        self.artifact_store.append_jsonl(BUILDS_ARTIFACT, r)
                        self._exported_keys.add((j, n))
                    out.append(r)
        return out

    def _wait_settled(self, ctx: Ctx, tracked: OptJobs, targets: OptJobs, base: IntMap) -> None:
        idle, t_jobs = 0, tuple(targets or ())
        while True:
            ctx.check()
            st, _, busy = self._poll(tuple(tracked or ()))
            built = ((st[b].last_build_number or 0) > base.get(b, 0) for b in t_jobs if b in st)
            if not busy and ((bool(t_jobs) and all(built)) or idle >= 3):
                return
            idle = 0 if busy else idle + 1
            ctx.sleep(self.poll_interval_seconds)

    def _run_job(self, ctx: Ctx, job: str, tracked: OptJobs = None) -> int:
        prev = self.jenkins.get_job_state(job).last_build_number or 0
        self.jenkins.invoke_job(job)
        self._wait_settled(ctx, tracked or (job,), (job,), {job: prev})
        return self.jenkins.get_job_state(job).last_build_number or 0

    def _prepare_and_launch(
        self, ctx: Ctx, cfg: ExperimentConfig
    ) -> tuple[WaveSpec, float, float, int]:
        self.storage.wait_for_repo_jobs_idle(ctx)
        self._export_completed()
        self.storage.enforce_watermarks(ctx)
        self.storage.reset_apt_wave(ctx)
        reconfig_s = 0.0
        if cfg.reconfigure and self.bootstrap is not None:
            t0 = ctx.clock.monotonic()
            self.bootstrap.reconfigure_jobs(ctx, cfg.to_bootstrap_options())
            reconfig_s = max(0.0, ctx.clock.monotonic() - t0)
            names, gn = self.jenkins.list_job_names(), self.jenkins.get_recent_build_numbers
            self._exported_keys &= {(j, n) for j in names for n in gn(j, None)}
        if self.jenkins.is_quieting_down():
            self.jenkins.cancel_quiet_down()
        if cfg.pipeline_jobs and cfg.docker_mode != core.DockerMode.BASELINE:
            num = self._run_job(ctx, PREPARE_BASE_IMAGES_JOB)
            ok = num > 0 and self.jenkins.get_build_record(PREPARE_BASE_IMAGES_JOB, num).status
            if str(ok).upper() != "SUCCESS":
                raise core.JenkinsOperationError(f"{PREPARE_BASE_IMAGES_JOB} failed")
        ctx.check()
        jobs = sorted(self.jenkins.list_job_names())
        src = [n for p in cfg.package_names for n in jobs if _matches_pkg(n, "Lsrc_uR__", p)]
        bins = [n for p in cfg.package_names for n in jobs if _matches_pkg(n, "Lbin_uR64__", p)]
        base = {j: (self.jenkins.get_job_state(j).last_build_number or 0) for j in jobs}
        pre_anon = self.docker.count_agent_anonymous_volumes(ctx)
        t_wave, use_w = ctx.clock.monotonic(), cfg.orchestration_mode == _WAVE_ORCH
        for job in (PIPELINE_WAVE_JOB,) if use_w else (src or (TRIGGER_JOBS_JOB,)):
            self.jenkins.invoke_job(job)
        return (src, bins, base), reconfig_s, t_wave, pre_anon

    def _drain_and_verify(self, ctx: Ctx, cfg: ExperimentConfig, w: WaveSpec) -> DrainRes:
        src, bins, base = w
        is_wave = cfg.orchestration_mode == _WAVE_ORCH
        extra = (PIPELINE_WAVE_JOB, PREPARE_BASE_IMAGES_JOB) if is_wave else ()
        self._wait_settled(ctx, (*src, *bins, *sm.REPO_MUTATION_JOBS, *extra), bins, base)
        self.storage.wait_for_repo_jobs_idle(ctx)
        recs = self._export_completed((*src, *bins), base)
        bin_rec, sync = [r for r in recs if r.job_name in set(bins)], SYNC_TESTING_JOB
        if not is_wave and sync in self.jenkins.list_job_names():
            s_num = self.jenkins.get_job_state(sync).last_build_number or 0
            if s_num <= base.get(sync, 0) and any(r.status.upper() == "SUCCESS" for r in bin_rec):
                self._run_job(ctx, sync, sm.REPO_MUTATION_JOBS)
                self.storage.wait_for_repo_jobs_idle(ctx)
        b_set = set(self.reprepro.list_packages(ctx, "building", architecture="amd64"))
        both = b_set & set(self.reprepro.list_packages(ctx, "testing", architecture="amd64"))
        p_n = cfg.package_names
        debs = ({f"ros-lyrical-{p.replace('_', '-')}", f"ros-lyrical-{p}"} for p in p_n)
        return recs, bin_rec, sum(bool(d & both) for d in debs)

    def _run_chaos(self, ctx: Ctx, sc: core.ScenarioId, cfg: ExperimentConfig) -> ChaosRes:
        (src, bins, base), _, _, _ = self._prepare_and_launch(ctx, cfg)
        all_jobs = (*src, *bins, *sm.REPO_MUTATION_JOBS, PIPELINE_WAVE_JOB, PREPARE_BASE_IMAGES_JOB)
        bin_set, idle = set(bins), 0
        while True:
            ctx.check()
            all_st, qn, busy = self._poll(all_jobs)
            st = {j: all_st[j] for j in (*src, *bins) if j in all_st}
            nb = {j: st[j].last_build_number or 0 for j in st}
            in_flight = [(j, nb[j] or base[j] + 1) for j in st if st[j].running]
            if sc == core.ScenarioId.S2:
                unbuilt = {b for b in bins if b in st and not st[b].running and nb[b] <= base[b]}
                pend = {j for j, s in st.items() if s.queued or j in qn} | unbuilt
                ready = len(in_flight) >= cfg.min_running and len(pend) >= cfg.min_queued
            else:
                b_run, pre = [j for j, _ in in_flight if j in bin_set], "Lbin_uR64__"
                spine = any(_matches_pkg(b, pre, p) for b in b_run for p in ("rcl", "rclcpp"))
                ready = spine or len(b_run) >= cfg.min_running
            if ready:
                break
            idle = 0 if busy else idle + 1
            if idle >= 5:
                raise core.JenkinsOperationError(f"{sc} settled before chaos threshold")
            ctx.sleep(self.poll_interval_seconds)

        if sc == core.ScenarioId.S3:
            self.docker.sigkill_jenkins_jvm(ctx)
        t0 = ctx.clock.monotonic()
        if sc == core.ScenarioId.S2:
            self.docker.restart_jenkins_service(ctx)
        else:
            self.docker.start_jenkins_service(ctx)
        while True:
            ctx.check()
            with contextlib.suppress(core.JenkinsOperationError):
                self.jenkins.list_job_names()
                self.jenkins.cancel_quiet_down()
                break
            ctx.sleep(self.poll_interval_seconds)
        rec_s = max(0.0, ctx.clock.monotonic() - t0)

        _, bin_rec, apt_ok = self._drain_and_verify(ctx, cfg, (src, bins, base))
        surv = 0
        for j, num in in_flight:
            with contextlib.suppress(core.JenkinsOperationError):
                surv += int(self.jenkins.get_build_record(j, num).status.upper() == "SUCCESS")
        done = sum(r.status.upper() == "SUCCESS" for r in {r.job_name: r for r in bin_rec}.values())
        tot, n_inf, lbl = len(bins) or len(cfg.package_names), len(in_flight), cfg.resolved_label()
        s_r, c_r = core.compute_survival_rate(surv, n_inf), core.compute_survival_rate(done, tot)
        res = core.ChaosScenarioResult(sc, lbl, n_inf, surv, s_r, done, tot, c_r, rec_s, apt_ok)
        self.artifact_store.append_jsonl(CHAOS_RESULTS_ARTIFACT, res)
        return res

    def run_s1(self, ctx: Ctx, cfg: ExperimentConfig) -> core.WaveSummary:
        wave, reconfig_s, t0, pre_anon = self._prepare_and_launch(ctx, cfg)
        all_rec, bin_rec, apt_ok = self._drain_and_verify(ctx, cfg, wave)
        wall_s = max(0.0, ctx.clock.monotonic() - t0)
        prep_recs = self._export_completed((PREPARE_BASE_IMAGES_JOB,), wave[2])
        post_anon = self.docker.count_agent_anonymous_volumes(ctx)
        eph_imgs = self.docker.count_agent_ephemeral_binarydeb_images(ctx)
        if apt_ok != len(cfg.package_names):
            raise core.StorageIntegrityError(f"Missing APT debs: {apt_ok}/{len(cfg.package_names)}")
        dm = cfg.docker_mode if cfg.pipeline_jobs else core.DockerMode.BASELINE
        ament_s = (
            sum(max(0.0, r.duration_seconds) for r in prep_recs if r.status.upper() == "SUCCESS")
            if dm == core.DockerMode.AMENT_BASE
            else 0.0
        )
        summary = core.summarize_wave(
            bin_rec or all_rec,
            cfg.resolved_label(),
            dm,
            reconfigure_seconds=reconfig_s,
            wall_clock_seconds=wall_s,
            post_wave_anon_volumes=max(0, post_anon - pre_anon),
            ephemeral_binarydeb_images=eph_imgs,
            ament_refresh_seconds=ament_s,
        )
        self.artifact_store.append_jsonl(WAVES_ARTIFACT, summary)
        return summary

    def run_s2(self, ctx: Ctx, cfg: ExperimentConfig) -> ChaosRes:
        return self._run_chaos(ctx, core.ScenarioId.S2, cfg)

    def run_s3(self, ctx: Ctx, cfg: ExperimentConfig) -> ChaosRes:
        return self._run_chaos(ctx, core.ScenarioId.S3, cfg)

    def run_s4(self, ctx: Ctx, mode: str = "warm-preserve") -> SnapPair:
        pre = self.storage.snapshot_storage(ctx, label="s4-pre-prune", persist=True)
        self.storage.prune_all(ctx, mode=mode)
        post = self.storage.snapshot_storage(ctx, label="s4-post-prune", persist=True)
        if post.anonymous_volumes != 0 or not post.reprepro_integrity_ok:
            raise core.StorageIntegrityError(f"S4 post-prune check failed: {post}")
        return pre, post
