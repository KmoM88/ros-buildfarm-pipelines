"""Aggregate S1-S4 JSON/JSONL metrics artifacts into the Iteration 1 Markdown report."""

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
_MIB: Final[float] = float(1024**2)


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

    def render_markdown(self, bundle: MetricsBundle) -> str:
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
        active = self.redactor if self.redactor is not None else adp.GLOBAL_REDACTOR
        return active.scrub("\n\n".join(blocks).rstrip() + "\n")

    def generate_report(
        self, ctx: core.DeadlineContext, *, output_path: Path | str = DEFAULT_REPORT_PATH
    ) -> GeneratedReport:
        bundle = self.load_bundle(ctx)
        ctx.check()
        markdown = self.render_markdown(bundle)
        active = self.redactor if self.redactor is not None else adp.GLOBAL_REDACTOR
        store = self.report_store if self.report_store is not None else self.metrics_store
        written = store.write_markdown(output_path, markdown, redactor=active)
        return GeneratedReport(written, markdown, bundle)
