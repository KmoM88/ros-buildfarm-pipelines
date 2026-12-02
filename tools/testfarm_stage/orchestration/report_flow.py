"""Render Option 1A Stage 1 Markdown metrics report from offline testfarm artifacts."""

from pathlib import Path
from typing import Any

from buildfarm_tools.adapters.artifact_store import ArtifactStorePort, FilesystemArtifactStore
from buildfarm_tools.adapters.logging_redactor import GLOBAL_REDACTOR
from testfarm_stage.core import naming_policy as np

DEFAULT_STAGE1_REPORT_PATH = Path("docs/reports/testfarm_stage1_metrics_report.md")
_JOBS = ("Lrel_poc_fs_trigger-jobs", "Lrel_poc_pipe_pipeline-trigger-wave", np.CLEAN_SLICE_JOB_NAME)
_S1_HDR = (
    *("Topology", "Succeeded", "Total Triggered", "Duplicate/Aborted", "Wall-Clock (s)"),
    *("Docker Build #1", "Task Gen", "Docker Build #2", "Compile", "Import Job (s)"),
    "Post-Cleanup Publish+Import (s)",
)
_S1_KEYS = (
    *("wall_clock_seconds", "mean_docker_build_1_seconds", "mean_task_gen_seconds"),
    *("mean_docker_build_2_seconds", "mean_compile_seconds", "mean_import_job_seconds"),
    "mean_post_cleanup_publish_seconds",
)
_S2_HDR = (
    *("Topology", "Target Wave", "In-Flight Survived", "Resumed After Restart"),
    *("Downstream Completed", "Controller Downtime (s)", "03-start-quiet Observed"),
    *("Quiet-Down (s)", "Testing Sync"),
)


def _c(val: object) -> str:
    return str(val).replace("|", "\\|").replace("\n", " ").strip() or "-"


def _table(headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> list[str]:
    hdr, sep = f"| {' | '.join(headers)} |", f"| {' | '.join('---' for _ in headers)} |"
    empty = [f"| {' | '.join(('_none_', *('-' for _ in headers[1:])))} |"]
    return [hdr, sep, *([f"| {' | '.join(r)} |" for r in rows] or empty)]


def _s1_row(w: dict[str, Any]) -> tuple[str, ...]:
    ok = f"{int(w.get('succeeded_count', 0))}/{int(w.get('package_count', 13))}"
    trig = str(int(w.get("total_builds_triggered", 0)))
    dup = str(int(w.get("duplicate_or_aborted_builds", 0)))
    vals = (f"{float(w.get(k) or 0.0):.1f}" for k in _S1_KEYS)
    return (f"`{_c(w.get('topology'))}`", ok, trig, dup, *vals)


def _s2_row(r: dict[str, Any]) -> tuple[str, ...]:
    head = (f"`{_c(r.get('topology'))}`", f"`{_c(r.get('target_wave'))}`")
    surv = f"{int(r.get('in_flight_survived', 0))}/{len(r.get('in_flight_jobs') or ())}"
    resumed = str(int(r.get("resumed_after_restart_count", 0)))
    done = str(int(r.get("queued_or_downstream_completed", 0)))
    down = f"{float(r.get('controller_downtime_seconds') or 0.0):.1f}"
    quiet = f"{float(r.get('quiet_down_seconds') or 0.0):.1f}"
    obs = str(bool(r.get("observed_start_quiet_mode", False)))
    return (*head, surv, resumed, done, down, obs, quiet, str(bool(r.get("sync_succeeded", False))))


def generate_stage1_report(
    artifact_store: ArtifactStorePort,
    *,
    jenkins_url: str = np.CANONICAL_TESTFARM_JENKINS_URL,
    report_path: Path | None = None,
) -> str:
    pre, base = artifact_store.read_json("preflight.json"), jenkins_url.rstrip("/")
    s1_w = artifact_store.read_jsonl("s1_waves.jsonl")
    s1_b = artifact_store.read_jsonl("s1_builds.jsonl")
    s2_r = artifact_store.read_jsonl("s2_reboot_results.jsonl")
    vs = [f"[`{v}`]({np.format_view_url(base, v)})" for v in np.EXPECTED_TESTFARM_VIEWS]
    js = [f"[`{j}`]({np.format_job_url(base, j)})" for j in _JOBS]
    p, ok_b = pre or {}, sum(1 for b in s1_b if str(b.get("status", "")).upper() == "SUCCESS")
    ver, fs_r, pp_r = _c(p.get("jenkins_version")), p.get("poc_fs_ready"), p.get("poc_pipe_ready")
    pre_ok = f"Jenkins `{ver}`, `poc_fs_ready={fs_r}`, `poc_pipe_ready={pp_r}`"
    lines = [
        "# Test Buildfarm Stage 1 Metrics Report (Option 1A: `poc_fs` vs. `poc_pipe`)\n",
        "## 1. Staging Environment & Clickable Jenkins Links",
        f"- **Controller**: `{_c(base)}`",
        f"- **Preflight**: {pre_ok if pre else '_No `preflight.json` recorded._'}",
        f"- **Staging Views**: {', '.join(vs)}",
        f"- **Entrypoint & Cleanup Jobs**: {', '.join(js)}",
        f"- **Recorded S1 Build Records**: `{len(s1_b)}` (`{ok_b}` `SUCCESS`)\n",
        "## 2. Scenario S1 — Steady-State Comparison (`poc_fs` vs. `poc_pipe`)",
        *_table(_S1_HDR, [_s1_row(w) for w in s1_w]),
        "\n## 3. Scenario S2 — Coordinated Master Reboot Survival",
        *_table(_S2_HDR, [_s2_row(r) for r in s2_r]),
    ]
    red = getattr(artifact_store, "_redactor", None) or getattr(artifact_store, "redactor", None)
    active = red or GLOBAL_REDACTOR
    md = active.scrub("\n".join(lines) + "\n")
    artifact_store.write_markdown("testfarm_stage1_metrics_report.md", md, redactor=active)
    if report_path is not None:
        rp = Path(report_path)
        FilesystemArtifactStore(rp.parent, redactor=active).write_markdown(rp.name, md)
    return md
