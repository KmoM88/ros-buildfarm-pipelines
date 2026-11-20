"""Aggregate S1-S4 JSON/JSONL metrics artifacts into Iteration 1 & 2 Markdown reports."""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import fmean
from typing import Any, Final

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from buildfarm_tools.orchestration import experiment_runner as er
from buildfarm_tools.orchestration import prod_baseline_flow as pbf
from buildfarm_tools.orchestration import storage_manager as sm

DEFAULT_REPORT_PATH: Final[str] = "docs/reports/iteration1_metrics_report.md"
DEFAULT_ITER2_REPORT_PATH: Final[str] = "docs/reports/iteration2_container_metrics_report.md"
_MIB: Final[float] = float(1024**2)
_WAVE_0_2_PKGS: Final[frozenset[str]] = frozenset(core.TIER_1A_PACKAGES[:3])
_DM, _WO = core.DockerMode, "option-a-wave-orchestrator"
_ITER1_S1_BASELINES: Final[tuple[core.WaveSummary, ...]] = tuple(
    core.WaveSummary(
        lbl, dm, n, n, span, 0.0, tg, db2, cmp_s, post_wave_anon_volumes=vols
    )
    for lbl, dm, n, span, tg, db2, cmp_s, vols in (
        ("freestyle (B1)", _DM.BASELINE, 14, core.ITER1_B1_MAKESPAN_S, 10.4, 73.5, 52.7, 6),
        (f"{_WO}-baseline (B5)", _DM.BASELINE, 13, 2874.2, 11.0, 149.3, 57.1, 0),
        (f"{_WO}-shared-generator (B9)", _DM.SHARED_GENERATOR, 13, 2460.4, 23.3, 83.4, 58.7, 0),
        (
            f"{_WO}-shared-generator-and-base (B10)",
            _DM.SHARED_GENERATOR_AND_BASE,
            13,
            core.ITER1_B10_MAKESPAN_S,
            28.1,
            49.2,
            49.9,
            0,
        ),
    )
)
_S3 = core.ScenarioId.S3
_ITER1_S3_BASELINES: Final[tuple[core.ChaosScenarioResult, ...]] = (
    core.ChaosScenarioResult(_S3, "freestyle (Iter 1)", 2, 0, 0.0, 13, 13, 100.0, 41.9, 13),
    core.ChaosScenarioResult(
        _S3, "option-a-wave-orchestrator-baseline (Iter 1)", 3, 3, 100.0, 13, 13, 100.0, 49.3, 13
    ),
)


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip() or "-"


def _parse_build_record(raw: Mapping[str, Any]) -> core.BuildRecord:
    secs = tuple(
        core.SectionTiming(str(s["name"]), float(s["duration_seconds"]))
        for s in raw.get("sections", ())
    )
    return core.BuildRecord(**{**raw, "sections": secs})


def _parse_prod_baseline(raw: Mapping[str, Any] | None) -> pbf.ProdBaselineSummary | None:
    if raw is None:
        return None
    sampled = tuple(_parse_build_record(item) for item in raw.get("sampled_builds", ()))
    return pbf.ProdBaselineSummary(**{**raw, "sampled_builds": sampled})


@dataclass(frozen=True)
class MetricsBundle:
    prod_baseline: pbf.ProdBaselineSummary | None = None
    waves: tuple[core.WaveSummary, ...] = ()
    builds: tuple[core.BuildRecord, ...] = ()
    chaos_results: tuple[core.ChaosScenarioResult, ...] = ()
    storage_snapshots: tuple[core.StorageSnapshot, ...] = ()


@dataclass(frozen=True)
class GeneratedReport:
    output_path: Path
    markdown: str
    bundle: MetricsBundle


def _render_prod_section(prod: pbf.ProdBaselineSummary | None) -> str:
    hdr = "## 1. Read-Only Production Baseline (`build.ros2.org`)\n"
    if prod is None:
        return f"{hdr}\n_No `prod_baseline.json` artifact recorded._"
    samples = ", ".join(
        f"`{_cell(r.job_name)}#{r.build_number}` ({r.duration_seconds:.1f}s)"
        for r in prod.sampled_builds
    )
    rows = [
        hdr,
        f"- **Status**: `{_cell(prod.status)}` (`{_cell(prod.jenkins_url)}`)",
        f"- **Discovered Jobs**: `{prod.sourcedeb_job_count}` sourcedeb, `{prod.binarydeb_job_count}` binarydeb",
        f"- **Sampled Builds ({len(prod.sampled_builds)})**: {samples or 'none'} — {_cell(prod.note)}",
    ]
    return "\n".join(rows)


def _render_builds_subsection(builds: Sequence[core.BuildRecord]) -> str:
    if not builds:
        return "_No `builds.jsonl` build records persisted._"
    bin_by_pkg: dict[str, list[core.BuildRecord]] = {}
    bin_all: list[core.BuildRecord] = []
    for rec in builds:
        if rec.job_name.startswith(pbf.LYRICAL_BINARYDEB_PREFIX):
            pkg = rec.job_name.removeprefix(pbf.LYRICAL_BINARYDEB_PREFIX).split("__", 1)[0]
            if pkg:
                bin_by_pkg.setdefault(pkg, []).append(rec)
                bin_all.append(rec)
    ok = sum(1 for r in builds if r.status.upper() == "SUCCESS")
    med = core.compute_section_medians(bin_all or builds)
    disks = [max(0.0, r.disk_kb) for r in builds if r.disk_kb > 0.0]
    rows = [
        "### Build Telemetry & Phase Medians (`builds.jsonl`)\n",
        f"- **Recorded Builds**: `{len(builds)}` (`{ok}/{len(builds)}` `SUCCESS`), mean disk `{fmean(disks) if disks else 0.0:.1f}` KB",
        f"- **Binarydeb Phase Medians (s)**: Docker #1 `{med['docker_build_1']:.1f}`, Task Gen `{med['task_gen']:.1f}`, Docker #2 `{med['docker_build_2']:.1f}`, Compile `{med['compile']:.1f}`, Publish/Import `{med['publish_import']:.1f}`",
    ]
    ordered = [p for p in core.TIER_1A_PACKAGES if p in bin_by_pkg]
    ordered.extend(sorted(set(bin_by_pkg) - set(ordered)))
    if ordered:
        rows.append("\n| Package | Latest Version | Binarydeb Mean (s) | Succeeded |")
        rows.append("| :--- | :--- | ---: | :---: |")
        for pkg in ordered[:15]:
            b_r = bin_by_pkg[pkg]
            ver = next((r.package_version for r in reversed(b_r) if r.package_version), "-")
            p_ok = sum(1 for r in b_r if r.status.upper() == "SUCCESS")
            rows.append(
                f"| `{_cell(pkg)}` | {_cell(ver)} | {fmean(r.duration_seconds for r in b_r):.1f} | {p_ok}/{len(b_r)} |"
            )
    return "\n".join(rows)


def _render_storage_section(snapshots: Sequence[core.StorageSnapshot]) -> str:
    hdr = "## 4. Scenario S4 — Storage Reclamation & Subsystem Integrity\n"
    if not snapshots:
        return f"{hdr}\n_No `storage_snapshots.jsonl` records persisted._"
    rows = [
        hdr,
        "| Snapshot | Jenkins Free (GiB) | Agent Free (GiB) | Repo Free (GiB) | Anon Volumes | `reprepro` Integrity |",
        "| :--- | ---: | ---: | ---: | ---: | :---: |",
    ]
    for s in snapshots:
        st = "PASS" if s.reprepro_integrity_ok else "FAIL"
        rows.append(
            f"| {_cell(s.label)} | {s.jenkins_free_bytes / core.GIB:.2f} | {s.agent_free_bytes / core.GIB:.2f} | {s.repo_free_bytes / core.GIB:.2f} | {s.anonymous_volumes} | {st} |"
        )
    by_lbl = {s.label: s for s in snapshots}
    if (pre := by_lbl.get("s4-pre-prune")) and (post := by_lbl.get("s4-post-prune")):
        jm = (post.jenkins_free_bytes - pre.jenkins_free_bytes) / _MIB
        am = (post.agent_free_bytes - pre.agent_free_bytes) / _MIB
        rm = (post.repo_free_bytes - pre.repo_free_bytes) / _MIB
        st = "PASS" if post.reprepro_integrity_ok else "FAIL"
        rows.append(
            f"\n- **S4 Reclamation Delta (`s4-pre-prune` -> `s4-post-prune`)**: Jenkins `{jm:+.1f}` MiB, Agent `{am:+.1f}` MiB, Repo `{rm:+.1f}` MiB; anonymous DinD volumes `{pre.anonymous_volumes} -> {post.anonymous_volumes}`; `reprepro` integrity `{st}`."
        )
    return "\n".join(rows)


def _bin_pkg(job_name: str) -> str | None:
    if not job_name.startswith(pbf.LYRICAL_BINARYDEB_PREFIX):
        return None
    return job_name.removeprefix(pbf.LYRICAL_BINARYDEB_PREFIX).split("__", 1)[0] or None


def _match_s1_wave_builds(
    waves: Sequence[core.WaveSummary], builds: Sequence[core.BuildRecord]
) -> list[tuple[core.WaveSummary, tuple[core.BuildRecord, ...]]]:
    dedup = {
        (r.job_name, r.build_number): (i, r)
        for i, r in reversed(list(enumerate(builds)))
        if _bin_pkg(r.job_name)
    }
    ordered = [r for _, r in sorted(dedup.values(), key=lambda p: (p[1].started_at_epoch, p[0]))]
    out: list[tuple[core.WaveSummary, tuple[core.BuildRecord, ...]]] = []
    cur = 0
    for w in waves:
        k = w.package_count
        cands: list[tuple[tuple[bool, bool, float, int], int, float]] = []
        for i in range(cur, len(ordered) - k + 1) if k > 0 else ():
            win = ordered[i : i + k]
            c = core.summarize_wave(win, w.label, w.docker_mode)
            err = (
                abs(c.mean_task_gen_seconds - w.mean_task_gen_seconds)
                + abs(c.mean_docker_build_2_seconds - w.mean_docker_build_2_seconds)
                + abs(c.mean_install_deps_seconds - w.mean_install_deps_seconds)
                + abs(c.mean_compile_seconds - w.mean_compile_seconds)
            )
            bad_pkg = len({_bin_pkg(r.job_name) for r in win}) != k
            rk = (bad_pkg, c.succeeded_count != w.succeeded_count, round(err, 4), i)
            cands.append((rk, i, err))
        _, bi, berr = min(cands, default=((), -1, 9.0))
        ok = bi >= 0 and berr <= 1.0
        out.append((w, tuple(ordered[bi : bi + k]) if ok else ()))
        cur = bi + k if ok else cur
    return out


def _render_iter2_phase_section(
    waves: Sequence[core.WaveSummary], builds: Sequence[core.BuildRecord]
) -> str:
    hdr = "## 2. Wave 0–2 (`ament_*`) vs. Wave 3–8 (`rcutils` -> `rclcpp`) Phase Breakdown\n"
    matched = [(w, recs) for w, recs in _match_s1_wave_builds(waves, builds) if recs]
    if not matched:
        return f"{hdr}\n_No matched S1 binarydeb build records in `builds.jsonl`._"
    tbl_hdr = (
        "| Configuration | Docker Mode | Tier Slice | Pkgs | Task Gen (s) "
        "| Docker Build #2 (s) | Install Deps (s) | Compile (s) | Mean Build (s) |"
    )
    rows = [hdr, tbl_hdr, "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    w38_setup: dict[core.DockerMode, tuple[core.WaveSummary, float, int]] = {}
    slices = ("Wave 0-2 (ament_*)", "Wave 3-8 (rcutils..rclcpp)")
    for w, recs in matched:
        w02 = [r for r in recs if _bin_pkg(r.job_name) in _WAVE_0_2_PKGS]
        w38 = [r for r in recs if _bin_pkg(r.job_name) not in _WAVE_0_2_PKGS]
        for tier_lbl, grp in zip(slices, (w02, w38), strict=True):
            if not grp:
                continue
            sub = core.summarize_wave(grp, w.label, w.docker_mode)
            mean_dur = fmean(r.duration_seconds for r in grp)
            rows.append(
                f"| {_cell(w.label)} | {_cell(w.docker_mode)} | {tier_lbl} | {len(grp)} "
                f"| {sub.mean_task_gen_seconds:.1f} | {sub.mean_docker_build_2_seconds:.1f} "
                f"| {sub.mean_install_deps_seconds:.1f} | {sub.mean_compile_seconds:.1f} "
                f"| {mean_dur:.1f} |"
            )
            if tier_lbl == slices[1]:
                setup_s = sub.mean_docker_build_2_seconds + sub.mean_install_deps_seconds
                w38_setup[w.docker_mode] = (w, setup_s, len(grp))
    if d3 := w38_setup.get(_DM.AMENT_BASE):
        d3_w, d3_s, n_w38 = d3
        if ref := (w38_setup.get(_DM.EPHEMERAL_RUN) or w38_setup.get(_DM.BUILDKIT_APT_CACHE)):
            ref_w, ref_s, _ = ref
            sav, ref_t = ref_s - d3_s, d3_w.ament_refresh_seconds
            tail = (
                f"`{sav:+.1f}s/pkg` saved; break-even at `{math.ceil(ref_t / sav)}` "
                f"packages vs. `{n_w38}` in Tier 1A"
                if sav > 0.0
                else f"`{sav:+.1f}s/pkg` delta; break-even not reached"
            )
            rows.append(
                f"\n- **`ament-base` (`D3`) Break-Even**: Refresh `{ref_t:.1f}s`; "
                f"Wave 3-8 setup `{ref_s:.1f}s -> {d3_s:.1f}s` vs. `{ref_w.docker_mode}` ({tail})."
            )
    return "\n".join(rows)


def _render_iter2_markdown(bundle: MetricsBundle) -> str:
    s1_tbl = core.format_iter2_comparison_table((*_ITER1_S1_BASELINES, *bundle.waves))
    s1_notes = ["- **Frozen Baselines**: `B1`, `B5`, `B9`, `B10` carried over from Iteration 1."]
    if full := [w for w in bundle.waves if 0 < w.package_count == w.succeeded_count]:
        win = min(full, key=lambda w: w.wall_clock_seconds)
        b10_d = (1.0 - win.wall_clock_seconds / core.ITER1_B10_MAKESPAN_S) * 100.0 + 0.0
        b1_d = (1.0 - win.wall_clock_seconds / core.ITER1_B1_MAKESPAN_S) * 100.0 + 0.0
        s1_notes.insert(
            0,
            f"- **Empirical Winner**: `{_cell(win.label)}` (`{_cell(win.docker_mode)}`, "
            f"`{win.succeeded_count}/{win.package_count}` succeeded, "
            f"`{win.wall_clock_seconds:.1f}s`; `{b10_d:+.1f}%` vs `B10`, `{b1_d:+.1f}%` vs `B1`).",
        )
    elif not bundle.waves:
        s1_notes.append("- _No Iteration 2 `waves.jsonl` wave summaries persisted yet._")
    s3_tbl = core.format_chaos_table((*_ITER1_S3_BASELINES, *bundle.chaos_results))
    s3_note = (
        f"\n\n- **Iteration 2 S3 Sign-Off**: `{len(bundle.chaos_results)}` live chaos run(s)."
        if bundle.chaos_results
        else "\n\n- _No live Iteration 2 `chaos_results.jsonl` records persisted yet._"
    )
    s4_sec = _render_storage_section(bundle.storage_snapshots)
    if bundle.waves:
        hyg = ", ".join(
            f"`{_cell(w.docker_mode)}` (vols=`{w.post_wave_anon_volumes}`, "
            f"tags=`{w.ephemeral_binarydeb_images}`)"
            for w in bundle.waves
        )
        s4_sec += f"\n- **Pre-Prune Wave DinD Hygiene**: {hyg}."
    hdr = (
        "# Iteration 2 Container & Docker Optimization Metrics Report — "
        "ROS 2 lyrical (resolute amd64)\n\n"
        f"- **Target Package Slice**: `{len(core.TIER_1A_PACKAGES)}` Tier 1A core `release` "
        "packages (`ament_package` -> `rclcpp`)\n"
        f"- **Controlled Baseline (`B10`)**: `{_WO}-shared-generator-and-base` (`1816.3s`)\n"
        f"- **Persisted Telemetry**: `{len(bundle.waves)}` S1 waves, `{len(bundle.builds)}` "
        f"builds, `{len(bundle.chaos_results)}` S3 chaos runs, "
        f"`{len(bundle.storage_snapshots)}` storage snapshots"
    )
    return "\n\n".join(
        (
            hdr,
            f"## 1. Controlled Baseline (`B10`) & Scenario S1 Comparison\n\n{s1_tbl}\n\n"
            + "\n".join(s1_notes),
            _render_iter2_phase_section(bundle.waves, bundle.builds),
            f"## 3. Winning-Mode Scenario S3 (`kill -9` Mid-Wave 3) Sign-Off\n\n{s3_tbl}{s3_note}",
            s4_sec,
        )
    )


@dataclass
class ReportingFlow:
    metrics_store: adp.ArtifactStorePort
    report_store: adp.ArtifactStorePort | None = None
    redactor: adp.RedactingFilter | None = None

    def load_bundle(self, ctx: core.DeadlineContext) -> MetricsBundle:
        ctx.check()
        rj = self.metrics_store.read_jsonl
        prod = _parse_prod_baseline(self.metrics_store.read_json(pbf.PROD_BASELINE_ARTIFACT))
        waves = tuple(
            core.WaveSummary(**{**r, "docker_mode": core.DockerMode(str(r["docker_mode"]))})
            for r in rj(er.WAVES_ARTIFACT)
        )
        builds = tuple(_parse_build_record(r) for r in rj(er.BUILDS_ARTIFACT))
        chaos = tuple(
            core.ChaosScenarioResult(**{**r, "scenario": core.ScenarioId(str(r["scenario"]))})
            for r in rj(er.CHAOS_RESULTS_ARTIFACT)
        )
        snaps = tuple(core.StorageSnapshot(**r) for r in rj(sm.STORAGE_SNAPSHOTS_ARTIFACT))
        return MetricsBundle(prod, waves, builds, chaos, snaps)

    def render_markdown(self, bundle: MetricsBundle, *, iteration: int = 1) -> str:
        if isinstance(iteration, bool) or iteration not in {1, 2}:
            raise ValueError(f"Unsupported report iteration: {iteration}")
        active = self.redactor if self.redactor is not None else adp.GLOBAL_REDACTOR
        if iteration == 2:
            return active.scrub(_render_iter2_markdown(bundle).rstrip() + "\n")
        s1_sec = "_No `waves.jsonl` steady-state wave summaries persisted._"
        if bundle.waves:
            s1_sec = core.format_s1_comparison_table(bundle.waves)
            first, best = bundle.waves[0], min(bundle.waves, key=lambda w: w.wall_clock_seconds)
            if len(bundle.waves) > 1 and first.wall_clock_seconds > 0.0:
                pct = (1.0 - best.wall_clock_seconds / first.wall_clock_seconds) * 100.0
                s1_sec += f"\n\n- **Fastest Wave**: `{_cell(best.label)}` (`{best.wall_clock_seconds:.1f}s` vs. `{_cell(first.label)}` `{first.wall_clock_seconds:.1f}s`, `{pct:+.1f}%` speedup)."
        chaos_sec = (
            core.format_chaos_table(bundle.chaos_results)
            if bundle.chaos_results
            else "_No `chaos_results.jsonl` chaos scenario results persisted._"
        )
        header = (
            "# Iteration 1 Empirical Metrics Report — ROS 2 `lyrical` (`resolute` `amd64`)\n\n"
            f"- **Target Package Slice**: `{len(core.TIER_1A_PACKAGES)}` Tier 1A core `release` packages (`ament_package` -> `rclcpp`)\n"
            f"- **Persisted Telemetry**: `{len(bundle.waves)}` S1 waves, `{len(bundle.builds)}` builds, `{len(bundle.chaos_results)}` S2/S3 chaos runs, `{len(bundle.storage_snapshots)}` storage snapshots"
        )
        blocks = (
            header,
            _render_prod_section(bundle.prod_baseline),
            f"## 2. Scenario S1 — Steady-State Wave & Docker Optimizations\n\n{s1_sec}\n\n{_render_builds_subsection(bundle.builds)}",
            f"## 3. Scenarios S2 & S3 — Controller Restart & SIGKILL Chaos\n\n{chaos_sec}",
            _render_storage_section(bundle.storage_snapshots),
        )
        return active.scrub("\n\n".join(blocks).rstrip() + "\n")

    def generate_report(
        self,
        ctx: core.DeadlineContext,
        *,
        output_path: Path | str | None = None,
        iteration: int = 1,
    ) -> GeneratedReport:
        if isinstance(iteration, bool) or iteration not in {1, 2}:
            raise ValueError(f"Unsupported report iteration: {iteration}")
        bundle = self.load_bundle(ctx)
        ctx.check()
        markdown = self.render_markdown(bundle, iteration=iteration)
        active = self.redactor if self.redactor is not None else adp.GLOBAL_REDACTOR
        store = self.report_store if self.report_store is not None else self.metrics_store
        default_out = DEFAULT_ITER2_REPORT_PATH if iteration == 2 else DEFAULT_REPORT_PATH
        resolved_out = default_out if output_path is None else output_path
        written = store.write_markdown(resolved_out, markdown, redactor=active)
        return GeneratedReport(written, markdown, bundle)
