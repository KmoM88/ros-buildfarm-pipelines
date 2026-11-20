"""Pure disk watermark policy evaluator for buildfarm storage reclamation."""

from dataclasses import dataclass

from buildfarm_tools.core.models import WatermarkLevel

GIB: int = 1024**3
WARNING_THRESHOLD_BYTES: int = 100 * GIB
CRITICAL_THRESHOLD_BYTES: int = 50 * GIB
NORMAL_ACTIONS: tuple[str, ...] = ("deleteunreferenced",)
WARNING_ACTIONS: tuple[str, ...] = ("prune_apt_incoming", "deleteunreferenced", "prune_agent_warm")
CRITICAL_ACTIONS: tuple[str, ...] = (
    "quiet_down",
    "export_metrics",
    "prune_jenkins_builds",
    "prune_agent_cold",
    "registry_gc",
)


@dataclass(frozen=True)
class WatermarkDecision:
    level: WatermarkLevel
    free_bytes: int
    actions: tuple[str, ...]


def evaluate_watermark(free_bytes: int) -> WatermarkDecision:
    if isinstance(free_bytes, bool) or not isinstance(free_bytes, int) or free_bytes < 0:
        raise ValueError(f"free_bytes must be a non-negative integer, got {free_bytes!r}")
    if free_bytes > WARNING_THRESHOLD_BYTES:
        return WatermarkDecision(WatermarkLevel.NORMAL, free_bytes, NORMAL_ACTIONS)
    if free_bytes >= CRITICAL_THRESHOLD_BYTES:
        return WatermarkDecision(WatermarkLevel.WARNING, free_bytes, WARNING_ACTIONS)
    return WatermarkDecision(WatermarkLevel.CRITICAL, free_bytes, CRITICAL_ACTIONS)
