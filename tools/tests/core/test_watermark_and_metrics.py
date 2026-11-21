"""Hermetic unit tests for disk watermark policy, survival rates, wave math, and tables."""

from pathlib import Path

import pytest

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from buildfarm_tools import orchestration as orch


def test_watermark_policy_boundaries() -> None:
    cases = (
        (100 * core.GIB + 1, core.WatermarkLevel.NORMAL, core.NORMAL_ACTIONS),
        (100 * core.GIB, core.WatermarkLevel.WARNING, core.WARNING_ACTIONS),
        (50 * core.GIB, core.WatermarkLevel.WARNING, core.WARNING_ACTIONS),
        (50 * core.GIB - 1, core.WatermarkLevel.CRITICAL, core.CRITICAL_ACTIONS),
        (0, core.WatermarkLevel.CRITICAL, core.CRITICAL_ACTIONS),
    )
    for free_bytes, expected_level, expected_actions in cases:
        d = core.evaluate_watermark(free_bytes)
        assert (d.level, d.free_bytes, d.actions) == (expected_level, free_bytes, expected_actions)
    for invalid in (-1, -50 * core.GIB, True):
        with pytest.raises(ValueError):
            core.evaluate_watermark(invalid)  # type: ignore[arg-type]


def test_survival_rate_wave_summary_and_markdown_tables() -> None:
    assert (core.compute_survival_rate(0, 0), core.compute_survival_rate(3, 3)) == (0.0, 100.0)
    assert core.compute_survival_rate(1, 4) == pytest.approx(25.0)
    for bad_s, bad_total in ((-1, 2), (2, -1), (3, 2), (True, 2)):
        with pytest.raises(ValueError):
            core.compute_survival_rate(bad_s, bad_total)  # type: ignore[arg-type]

    sec = core.SectionTiming
    secs1 = (
        sec("Build Dockerfile - binarydeb task", 10.0),
        sec("Generate Dockerfile - binarydeb task", 2.0),
        sec("Run Dockerfile - binarydeb task", 8.0),
        sec("Build Dockerfile - build binarydeb", 20.0),
        sec("Run Dockerfile - build binarydeb", 35.0),
        sec("Upload artifacts", 5.0),
    )
    secs2 = (
        sec("Build Dockerfile - binarydeb task", 14.0),
        sec("Run Dockerfile - binarydeb task", 16.0),
        sec("Build Dockerfile - build binarydeb", 30.0),
        sec("Run Dockerfile - build binarydeb", 85.0),
        sec("Publish & Import", 5.0),
    )
    rec1 = core.BuildRecord("Lbin_rcutils", 1, "SUCCESS", 80.0, 1000.0, None, secs1, 120.0)
    rec2 = core.BuildRecord("Lbin_rclcpp", 1, "SUCCESS", 150.0, 1050.0, None, secs2, 180.0)
    summary = core.summarize_wave(
        (rec1, rec2),
        "Option A (baseline)",
        core.DockerMode.BASELINE,
        reconfigure_seconds=12.4,
        controller_heap_note="410 MB peak",
    )
    assert (summary.package_count, summary.succeeded_count) == (2, 2)
    assert (summary.wall_clock_seconds, summary.mean_build_disk_kb) == (200.0, 150.0)
    assert (summary.mean_docker_build_1_seconds, summary.mean_task_gen_seconds) == (12.0, 13.0)
    assert (summary.mean_docker_build_2_seconds, summary.mean_compile_seconds) == (25.0, 60.0)
    assert summary.mean_publish_import_seconds == pytest.approx(5.0)
    assert core.compute_section_medians((rec1, rec2))["compile"] == pytest.approx(60.0)
    assert core.summarize_wave((), "Empty", core.DockerMode.BASELINE).package_count == 0

    s1_md = core.format_s1_comparison_table((summary,))
    assert "| Option A (baseline) | baseline | 2/2 | 200.0 |" in s1_md and "410 MB peak" in s1_md
    chaos = core.ChaosScenarioResult(
        core.ScenarioId.S3, "Option A", 3, 3, 100.0, 13, 13, 100.0, 18.5, 13
    )
    assert "| S3 | Option A | 3/3 (100.0%) |" in core.format_chaos_table((chaos,))


def test_iter2_docker_modes_install_deps_and_wave_summary_jsonl_roundtrip(tmp_path: Path) -> None:
    assert (
        core.DockerMode.BUILDKIT_APT_CACHE.value,
        core.DockerMode.EPHEMERAL_RUN.value,
        core.DockerMode.AMENT_BASE.value,
    ) == ("buildkit-apt-cache", "ephemeral-run", "ament-base")
    sec = core.SectionTiming
    r1 = core.BuildRecord(
        "Lbin_rcutils",
        1,
        "SUCCESS",
        40.0,
        10.0,
        sections=(sec("install binarydeb build-depends", 9.0), sec("compile", 25.0)),
    )
    r2 = core.BuildRecord(
        "Lbin_rclcpp",
        1,
        "SUCCESS",
        50.0,
        20.0,
        sections=(sec("install build-depends", 15.0), sec("compile", 31.0)),
    )
    assert core.compute_section_medians((r1, r2))["install_deps"] == pytest.approx(12.0)
    w_iter2 = core.summarize_wave(
        (r1, r2),
        "D3",
        core.DockerMode.AMENT_BASE,
        post_wave_anon_volumes=0,
        ephemeral_binarydeb_images=0,
        ament_refresh_seconds=28.4,
    )
    assert (w_iter2.mean_install_deps_seconds, w_iter2.ament_refresh_seconds) == (12.0, 28.4)
    store = adp.FilesystemArtifactStore(tmp_path)
    store.append_jsonl(
        orch.WAVES_ARTIFACT,
        {
            "label": "iter1-legacy",
            "docker_mode": "shared-generator-and-base",
            "package_count": 13,
            "succeeded_count": 13,
            "wall_clock_seconds": 1816.3,
        },
    )
    store.append_jsonl(orch.WAVES_ARTIFACT, w_iter2)
    loaded = orch.ReportingFlow(store).load_bundle(core.DeadlineContext.from_timeout(10.0)).waves
    assert loaded[0].mean_install_deps_seconds == 0.0 and loaded[0].ament_refresh_seconds == 0.0
    assert loaded[0].post_wave_anon_volumes == 0 and loaded[0].ephemeral_binarydeb_images == 0
    assert loaded[1] == w_iter2

    assert (core.ITER1_B1_MAKESPAN_S, core.ITER1_B10_MAKESPAN_S) == (2709.9, 1816.3)
    w_b10 = core.WaveSummary(
        "B10", core.DockerMode.SHARED_GENERATOR_AND_BASE, 13, 13, 1816.3, 0.0, 28.1, 49.2, 49.9
    )
    w_d2 = core.WaveSummary(
        "D2", core.DockerMode.EPHEMERAL_RUN, 13, 13, 1453.04, 0.0, 27.0, 0.0, 49.0, 0.0, 0.0, 0.0,
        "", 12.5, 0, 0, 0.0,
    )
    iter2_md = core.format_iter2_comparison_table((w_b10, w_d2))
    assert "| vs B10 (%) | vs B1 (%) | Task Gen (s) | Docker Build #2 (s) |" in iter2_md
    assert "| Install Deps (s) | Compile (s) | Ament Refresh (s) | Anon Vols |" in iter2_md
    assert "| B10 | shared-generator-and-base | 13/13 | 1816.3 | +0.0% | +33.0% |" in iter2_md
    assert "| D2 | ephemeral-run | 13/13 | 1453.0 | +20.0% | +46.4% | 27.0 | 0.0 |" in iter2_md
    assert "| 12.5 | 49.0 | 0.0 | 0 | 0 |" in iter2_md
