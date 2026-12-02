"""Frozen domain models and enums for Option 1A test buildfarm staging."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


class TopologySelection(StrEnum):
    POC_FS = "poc_fs"
    POC_PIPE = "poc_pipe"
    BOTH = "both"


@dataclass(frozen=True)
class RenderedStageBundle:
    topology: TopologySelection
    views: Mapping[str, str]
    jobs: Mapping[str, str]


@dataclass(frozen=True)
class ReadinessReport:
    jenkins_url: str
    jenkins_version: str | None
    quieting_down: bool
    write_crumb_ok: bool | None
    total_jobs: int
    queued_items: int
    role_executors: Mapping[str, int]
    non_poc_job_collisions: tuple[str, ...]
    non_poc_view_collisions: tuple[str, ...]
    existing_poc_jobs: tuple[str, ...]
    existing_poc_views: tuple[str, ...]
    required_plugins: Mapping[str, str | None]
    optional_plugins: Mapping[str, str | None]
    pgp_key_verified: bool | None
    poc_fs_ready: bool
    poc_pipe_ready: bool


@dataclass(frozen=True)
class StageWaveSummary:
    label: str
    topology: str
    package_count: int
    succeeded_count: int
    total_builds_triggered: int
    duplicate_or_aborted_builds: int
    wall_clock_seconds: float
    mean_docker_build_1_seconds: float = 0.0
    mean_task_gen_seconds: float = 0.0
    mean_docker_build_2_seconds: float = 0.0
    mean_compile_seconds: float = 0.0
    mean_import_job_seconds: float = 0.0
    mean_post_cleanup_publish_seconds: float = 0.0


@dataclass(frozen=True)
class RebootSurvivalResult:
    topology: str
    target_wave: str
    in_flight_jobs: tuple[str, ...]
    in_flight_survived: int
    resumed_after_restart_count: int
    queued_or_downstream_completed: int
    controller_downtime_seconds: float
    observed_start_quiet_mode: bool
    quiet_down_seconds: float
    sync_succeeded: bool = False
