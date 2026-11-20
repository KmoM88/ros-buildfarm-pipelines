"""Subsystem-safe APT, DinD, registry, and Jenkins storage lifecycle manager."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

from buildfarm_tools import adapters as adp
from buildfarm_tools import core

type Ctx = core.DeadlineContext

REPO_MUTATION_JOBS: Final[tuple[str, ...]] = (
    "Lrel_import-package",
    "Lrel_sync-packages-to-testing_resolute_amd64",
    "Lrel_sync-packages-to-main",
    "import_upstream",
)
PRUNED_BUILDS_ARTIFACT: Final[str] = "pruned_builds.jsonl"
EXPORTED_BUILDS_ARTIFACT: Final[str] = "exported_builds.jsonl"
STORAGE_SNAPSHOTS_ARTIFACT: Final[str] = "storage_snapshots.jsonl"
CONTAINER_DISK_PATHS: Final[tuple[tuple[str, str], ...]] = (
    (adp.JENKINS_CONTAINER, "/var/lib/jenkins"),
    (adp.AGENT_CONTAINER, "/var/lib/docker"),
    (adp.REPO_CONTAINER, "/var/repos"),
)


@dataclass
class StorageManager:
    jenkins: adp.JenkinsPort
    docker: adp.DockerPort
    reprepro: adp.RepreproPort
    artifact_store: adp.ArtifactStorePort
    poll_interval_seconds: float = 2.0

    def snapshot_storage(
        self,
        ctx: Ctx,
        label: str = "snapshot",
        *,
        verify_reprepro: bool = True,
        persist: bool = False,
    ) -> core.StorageSnapshot:
        ctx.check()
        free = [self.docker.get_free_disk_bytes(ctx, c, p) for c, p in CONTAINER_DISK_PATHS]
        anon_vols = self.docker.count_agent_anonymous_volumes(ctx)
        integrity_ok = True
        if verify_reprepro:
            try:
                self.reprepro.verify_integrity(ctx)
            except core.StorageIntegrityError:
                integrity_ok = False
        snap = core.StorageSnapshot(label, free[0], free[1], free[2], anon_vols, integrity_ok)
        if persist:
            self.artifact_store.append_jsonl(STORAGE_SNAPSHOTS_ARTIFACT, snap)
        return snap

    def wait_for_repo_jobs_idle(
        self, ctx: Ctx, *, poll_interval_seconds: float | None = None
    ) -> None:
        interval = (
            self.poll_interval_seconds if poll_interval_seconds is None else poll_interval_seconds
        )
        if interval <= 0:
            raise ValueError(f"poll_interval_seconds must be > 0, got {interval}")
        while True:
            ctx.check()
            existing = set(self.jenkins.list_job_names())
            queued = {item.job_name for item in self.jenkins.get_queue_items()}
            busy = False
            for name in REPO_MUTATION_JOBS:
                st = self.jenkins.get_job_state(name) if name in existing else None
                if name in queued or (st is not None and (st.running or st.queued)):
                    busy = True
            if not busy:
                return
            ctx.sleep(interval)

    def prune_apt_incoming(self, ctx: Ctx, max_age_minutes: int = 60) -> list[str]:
        self.wait_for_repo_jobs_idle(ctx)
        return self.reprepro.prune_incoming_queue(ctx, max_age_minutes=max_age_minutes)

    def reset_apt_wave(
        self,
        ctx: Ctx,
        pattern: str = "ros-lyrical-*",
        *,
        codename: str = adp.DEFAULT_CODENAME,
        suite_repos: Sequence[str] = adp.SUITE_REPOS,
    ) -> None:
        core.SafetyPolicy.validate_reprepro_operation(pattern)
        self.wait_for_repo_jobs_idle(ctx)
        self.reprepro.remove_matched(ctx, pattern, codename=codename, suite_repos=suite_repos)
        self.reprepro.delete_unreferenced_and_clear_vanished(ctx, suite_repos=suite_repos)
        self.reprepro.verify_integrity(ctx, suite_repos=suite_repos)

    def _collect_builds(
        self, ctx: Ctx, skip_newest: int, artifact_path: str, *, delete: bool
    ) -> list[core.BuildRecord]:
        ctx.check()
        records: list[core.BuildRecord] = []
        for job_name in sorted(self.jenkins.list_job_names()):
            ctx.check()
            nums = self.jenkins.get_recent_build_numbers(job_name, limit=None)
            for build_num in reversed(nums[skip_newest:]):
                ctx.check()
                rec = self.jenkins.get_build_record(job_name, build_num)
                if rec.status == "RUNNING":
                    continue
                self.artifact_store.append_jsonl(artifact_path, rec)
                if delete:
                    self.jenkins.delete_build(job_name, build_num)
                records.append(rec)
        return records

    def export_build_metrics(
        self, ctx: Ctx, *, artifact_path: str = EXPORTED_BUILDS_ARTIFACT
    ) -> list[core.BuildRecord]:
        return self._collect_builds(ctx, 0, artifact_path, delete=False)

    def prune_jenkins_builds(
        self, ctx: Ctx, keep_last: int = 10, *, artifact_path: str = PRUNED_BUILDS_ARTIFACT
    ) -> list[core.BuildRecord]:
        if isinstance(keep_last, bool) or not isinstance(keep_last, int) or keep_last < 0:
            raise ValueError(f"keep_last must be a non-negative integer, got {keep_last!r}")
        return self._collect_builds(ctx, keep_last, artifact_path, delete=True)

    def prune_all(
        self,
        ctx: Ctx,
        mode: str = "warm-preserve",
        *,
        keep_last: int = 10,
        max_age_minutes: int = 60,
        registry_gc: bool = True,
    ) -> core.StorageSnapshot:
        if mode not in {"warm-preserve", "cold-reset"}:
            raise ValueError(f"Unsupported prune mode: {mode!r}")
        self.prune_apt_incoming(ctx, max_age_minutes=max_age_minutes)
        self.wait_for_repo_jobs_idle(ctx)
        self.reprepro.delete_unreferenced_and_clear_vanished(ctx)
        self.reprepro.verify_integrity(ctx)
        self.prune_jenkins_builds(ctx, keep_last=keep_last)
        self.docker.prune_agent_docker(ctx, mode=mode)
        if registry_gc:
            self.docker.garbage_collect_registry(ctx)
        return self.snapshot_storage(ctx, label=f"prune-{mode}")

    def _delete_unreferenced_idle(self, ctx: Ctx) -> None:
        self.wait_for_repo_jobs_idle(ctx)
        self.reprepro.delete_unreferenced_and_clear_vanished(ctx)

    def enforce_watermarks(self, ctx: Ctx) -> core.WatermarkDecision:
        ctx.check()
        min_free = min(self.docker.get_free_disk_bytes(ctx, c, p) for c, p in CONTAINER_DISK_PATHS)
        decision = core.evaluate_watermark(min_free)
        handlers: dict[str, Callable[[], object]] = {
            "prune_apt_incoming": lambda: self.prune_apt_incoming(ctx),
            "deleteunreferenced": lambda: self._delete_unreferenced_idle(ctx),
            "prune_agent_warm": lambda: self.docker.prune_agent_docker(ctx, mode="warm-preserve"),
            "quiet_down": self.jenkins.quiet_down,
            "export_metrics": lambda: self.export_build_metrics(ctx),
            "prune_jenkins_builds": lambda: self.prune_jenkins_builds(ctx, keep_last=3),
            "prune_agent_cold": lambda: self.docker.prune_agent_docker(ctx, mode="cold-reset"),
            "registry_gc": lambda: self.docker.garbage_collect_registry(ctx),
        }
        for action in decision.actions:
            if (fn := handlers.get(action)) is None:
                raise ValueError(f"Unsupported watermark action: {action!r}")
            fn()
        return decision
