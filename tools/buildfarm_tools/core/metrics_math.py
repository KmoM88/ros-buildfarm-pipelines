"""Pure survival, phase-breakdown math, and GitHub-Flavored Markdown table formatters."""

from collections.abc import Sequence
from statistics import fmean, median

from buildfarm_tools.core.models import BuildRecord, ChaosScenarioResult, DockerMode, WaveSummary

ITER1_B1_MAKESPAN_S = 2709.9
ITER1_B10_MAKESPAN_S = 1816.3

_CATEGORIES = (
    "docker_build_1",
    "task_gen",
    "docker_build_2",
    "install_deps",
    "compile",
    "publish_import",
)
_INSTALL_KEYS = ("install binarydeb build-depends", "install build-depends", "install_deps")
_TASK_KEYS = ("binarydeb task", "sourcedeb task", "task gen")
_COMPILE_KEYS = ("run dockerfile", "compile", "dpkg-buildpackage", "build package")
_PUBLISH_KEYS = ("publish", "upload", "import", "rsync", "sync")


def _classify_section(name: str) -> str | None:
    low = name.strip().lower()
    if low in {"build dockerfile - build binarydeb", "build dockerfile #2"}:
        return "docker_build_2"
    if low.startswith("build dockerfile"):
        return "docker_build_1"
    if any(k in low for k in _INSTALL_KEYS):
        return "install_deps"
    if low == "generate dockerfile" or any(k in low for k in _TASK_KEYS):
        return "task_gen"
    if any(k in low for k in _COMPILE_KEYS):
        return "compile"
    return "publish_import" if any(k in low for k in _PUBLISH_KEYS) else None


def _per_record_totals(records: Sequence[BuildRecord]) -> dict[str, list[float]]:
    totals: dict[str, list[float]] = {cat: [] for cat in _CATEGORIES}
    for rec in records:
        buckets = dict.fromkeys(_CATEGORIES, 0.0)
        for sec in rec.sections:
            if (cat := _classify_section(sec.name)) is not None:
                buckets[cat] += max(0.0, sec.duration_seconds)
        for cat in _CATEGORIES:
            totals[cat].append(buckets[cat])
    return totals


def compute_survival_rate(survived: int, total_in_flight: int) -> float:
    bad_type = isinstance(survived, bool) or isinstance(total_in_flight, bool)
    if bad_type or survived < 0 or total_in_flight < 0 or survived > total_in_flight:
        raise ValueError(f"Invalid survival counts: survived={survived}, total={total_in_flight}")
    return 0.0 if total_in_flight == 0 else (survived / total_in_flight) * 100.0


def compute_section_medians(records: Sequence[BuildRecord]) -> dict[str, float]:
    return {cat: float(median(v)) if v else 0.0 for cat, v in _per_record_totals(records).items()}


def summarize_wave(
    records: Sequence[BuildRecord],
    label: str,
    docker_mode: DockerMode,
    *,
    reconfigure_seconds: float = 0.0,
    controller_heap_note: str = "",
    wall_clock_seconds: float | None = None,
    post_wave_anon_volumes: int = 0,
    ephemeral_binarydeb_images: int = 0,
    ament_refresh_seconds: float = 0.0,
) -> WaveSummary:
    timed = [r for r in records if r.started_at_epoch > 0.0]
    if wall_clock_seconds is not None:
        span = wall_clock_seconds
    elif timed:
        span = max(r.started_at_epoch + max(0.0, r.duration_seconds) for r in timed) - min(
            r.started_at_epoch for r in timed
        )
    else:
        span = sum(max(0.0, r.duration_seconds) for r in records)
    totals = _per_record_totals(records)
    avg = lambda vals: fmean(vals) if vals else 0.0
    return WaveSummary(
        label=label,
        docker_mode=docker_mode,
        package_count=len(records),
        succeeded_count=sum(1 for r in records if r.status.upper() == "SUCCESS"),
        wall_clock_seconds=span,
        mean_docker_build_1_seconds=avg(totals["docker_build_1"]),
        mean_task_gen_seconds=avg(totals["task_gen"]),
        mean_docker_build_2_seconds=avg(totals["docker_build_2"]),
        mean_compile_seconds=avg(totals["compile"]),
        mean_publish_import_seconds=avg(totals["publish_import"]),
        reconfigure_seconds=reconfigure_seconds,
        mean_build_disk_kb=avg([max(0.0, r.disk_kb) for r in records]),
        controller_heap_note=controller_heap_note,
        mean_install_deps_seconds=avg(totals["install_deps"]),
        post_wave_anon_volumes=post_wave_anon_volumes,
        ephemeral_binarydeb_images=ephemeral_binarydeb_images,
        ament_refresh_seconds=ament_refresh_seconds,
    )


def _cell(text: str) -> str:
    return text.replace("|", "\\|").strip() or "-"


def format_s1_comparison_table(summaries: Sequence[WaveSummary]) -> str:
    hdr = (
        "| Configuration | Docker Mode | Succeeded | Wave Makespan (s) | Docker Build #1 (s) "
        "| Task Gen (s) | Docker Build #2 (s) | Compile (s) | Publish & Import (s) "
        "| Reconfigure (s) | Disk/Build (KB) | Controller Heap / GC |"
    )
    sep = "| :--- | :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |"
    rows = [hdr, sep]
    for s in summaries:
        rows.append(
            f"| {_cell(s.label)} | {_cell(str(s.docker_mode))} | {s.succeeded_count}/{s.package_count} "
            f"| {s.wall_clock_seconds:.1f} | {s.mean_docker_build_1_seconds:.1f} "
            f"| {s.mean_task_gen_seconds:.1f} | {s.mean_docker_build_2_seconds:.1f} "
            f"| {s.mean_compile_seconds:.1f} | {s.mean_publish_import_seconds:.1f} "
            f"| {s.reconfigure_seconds:.1f} | {s.mean_build_disk_kb:.1f} | {_cell(s.controller_heap_note)} |"
        )
    return "\n".join(rows)


def format_iter2_comparison_table(summaries: Sequence[WaveSummary]) -> str:
    hdr = (
        "| Configuration | Docker Mode | Succeeded | Wave Makespan (s) | vs B10 (%) | vs B1 (%) "
        "| Task Gen (s) | Docker Build #2 (s) | Install Deps (s) | Compile (s) "
        "| Ament Refresh (s) | Anon Vols | Ephemeral Tags |"
    )
    sep = (
        "| :--- | :--- | :---: | ---: | ---: | ---: | ---: "
        "| ---: | ---: | ---: | ---: | ---: | ---: |"
    )
    rows = [hdr, sep]
    for s in summaries:
        vs_b10 = (1.0 - s.wall_clock_seconds / ITER1_B10_MAKESPAN_S) * 100.0 + 0.0
        vs_b1 = (1.0 - s.wall_clock_seconds / ITER1_B1_MAKESPAN_S) * 100.0 + 0.0
        rows.append(
            f"| {_cell(s.label)} | {_cell(str(s.docker_mode))} "
            f"| {s.succeeded_count}/{s.package_count} "
            f"| {s.wall_clock_seconds:.1f} | {vs_b10:+.1f}% | {vs_b1:+.1f}% "
            f"| {s.mean_task_gen_seconds:.1f} | {s.mean_docker_build_2_seconds:.1f} "
            f"| {s.mean_install_deps_seconds:.1f} | {s.mean_compile_seconds:.1f} "
            f"| {s.ament_refresh_seconds:.1f} | {s.post_wave_anon_volumes} "
            f"| {s.ephemeral_binarydeb_images} |"
        )
    return "\n".join(rows)


def format_chaos_table(results: Sequence[ChaosScenarioResult]) -> str:
    hdr = "| Scenario | Configuration | In-Flight Survived | Cascade Completed | Recovery Time (s) | APT Packages Verified |"
    rows = [hdr, "| :--- | :--- | :---: | :---: | ---: | ---: |"]
    for r in results:
        rows.append(
            f"| {_cell(str(r.scenario))} | {_cell(r.label)} "
            f"| {r.in_flight_survived}/{r.in_flight_total} ({r.in_flight_survival_rate:.1f}%) "
            f"| {r.cascade_completed}/{r.cascade_total} ({r.cascade_completion_rate:.1f}%) "
            f"| {r.recovery_seconds:.1f} | {r.apt_packages_verified} |"
        )
    return "\n".join(rows)
