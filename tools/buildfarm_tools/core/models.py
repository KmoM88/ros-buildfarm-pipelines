"""Frozen domain models, enums, and canonical package slice constants."""

from dataclasses import dataclass
from enum import StrEnum


class DockerMode(StrEnum):
    BASELINE = "baseline"
    SHARED_GENERATOR = "shared-generator"
    SHARED_GENERATOR_AND_BASE = "shared-generator-and-base"
    BUILDKIT_APT_CACHE = "buildkit-apt-cache"
    EPHEMERAL_RUN = "ephemeral-run"
    AMENT_BASE = "ament-base"


class OrchestrationMode(StrEnum):
    REVERSE_TRIGGER = "reverse-trigger"
    WAVE_ORCHESTRATOR = "wave-orchestrator"


class ScenarioId(StrEnum):
    S1 = "S1"
    S2 = "S2"
    S3 = "S3"
    S4 = "S4"


class WatermarkLevel(StrEnum):
    NORMAL = "normal"
    WARNING = "warning"
    CRITICAL = "critical"


TIER_1A_PACKAGES: tuple[str, ...] = (
    "ament_package",
    "ament_cmake_core",
    "ament_cmake",
    "rcutils",
    "rcpputils",
    "rosidl_typesupport_interface",
    "rmw",
    "rmw_implementation_cmake",
    "rcl_logging_interface",
    "rcl_logging_spdlog",
    "rcl_yaml_param_parser",
    "rcl",
    "rclcpp",
)


@dataclass(frozen=True)
class SectionTiming:
    name: str
    duration_seconds: float


@dataclass(frozen=True)
class BuildRecord:
    job_name: str
    build_number: int
    status: str
    duration_seconds: float
    started_at_epoch: float = 0.0
    package_version: str | None = None
    sections: tuple[SectionTiming, ...] = ()
    disk_kb: float = 0.0
    resumed_after_restart: bool = False


@dataclass(frozen=True)
class WaveSummary:
    label: str
    docker_mode: DockerMode
    package_count: int
    succeeded_count: int
    wall_clock_seconds: float
    mean_docker_build_1_seconds: float = 0.0
    mean_task_gen_seconds: float = 0.0
    mean_docker_build_2_seconds: float = 0.0
    mean_compile_seconds: float = 0.0
    mean_publish_import_seconds: float = 0.0
    reconfigure_seconds: float = 0.0
    mean_build_disk_kb: float = 0.0
    controller_heap_note: str = ""
    mean_install_deps_seconds: float = 0.0
    post_wave_anon_volumes: int = 0
    ephemeral_binarydeb_images: int = 0
    ament_refresh_seconds: float = 0.0


@dataclass(frozen=True)
class ChaosScenarioResult:
    scenario: ScenarioId
    label: str
    in_flight_total: int
    in_flight_survived: int
    in_flight_survival_rate: float
    cascade_completed: int
    cascade_total: int
    cascade_completion_rate: float
    recovery_seconds: float
    apt_packages_verified: int = 0


@dataclass(frozen=True)
class StorageSnapshot:
    label: str
    jenkins_free_bytes: int
    agent_free_bytes: int
    repo_free_bytes: int
    anonymous_volumes: int = 0
    reprepro_integrity_ok: bool = True
