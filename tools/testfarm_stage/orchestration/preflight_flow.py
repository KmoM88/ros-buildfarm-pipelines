"""Option 1A pre-flight controller readiness, collision, plugin, and PGP key checks."""

import dataclasses
from pathlib import Path

import yaml

from buildfarm_tools import adapters as ba
from buildfarm_tools import core as bc
from testfarm_stage import core as tc
from testfarm_stage.orchestration.cleanup_flow import is_missing_job_error

_ROLES = ("buildagent", "building_repository", "agent_on_jenkins")


def _check_write_crumb(jenkins: ba.JenkinsPort) -> bool:
    req = getattr(jenkins, "requester", None)
    fn = getattr(jenkins, "verify_write_crumb", None) or getattr(req, "_get_crumb_data", None)
    try:
        return bool(fn()) if callable(fn) else bool(getattr(jenkins, "allow_mutation", True))
    except (bc.JenkinsOperationError, RuntimeError, OSError, SyntaxError, ValueError):
        return False


def _verify_pgp_key(jenkins: ba.JenkinsPort, index_path: Path | None, ref_job: str) -> bool | None:
    if index_path is None or not index_path.is_file():
        return None
    try:
        ref_xml = jenkins.get_job_config(ref_job)
    except bc.JenkinsOperationError as exc:
        if is_missing_job_error(exc):
            return None
        raise
    raw = yaml.safe_load(index_path.read_text(encoding="utf-8")) or {}
    if not (keys := (raw.get("prerequisites") or {}).get("debian_repository_keys") or []):
        return False
    raw_lines = (ln.strip() for ln in str(keys[0]).splitlines())
    lines = [s for s in raw_lines if s and not s.startswith("-----") and ":" not in s]
    b, compact = "".join(lines), "".join(ref_xml.split())
    return bool(b) and (b in compact or all(x in ref_xml for x in lines))


def run_preflight(
    ctx: bc.DeadlineContext,
    jenkins: ba.JenkinsPort,
    *,
    jenkins_url: str = tc.CANONICAL_TESTFARM_JENKINS_URL,
    check_write_crumb: bool = False,
    config_index_path: Path | None = None,
    reference_job_name: str = "Rsrc_uR__ament_package__ubuntu_resolute__source",
    artifact_store: ba.ArtifactStorePort | None = None,
) -> tc.ReadinessReport:
    (ctx.check(), jobs := sorted(jenkins.list_job_names()))
    (ctx.check(), inv := jenkins.get_controller_inventory())
    (ctx.check(), queue := jenkins.get_queue_items())
    crumb = _check_write_crumb(jenkins) if check_write_crumb else None
    pgp = _verify_pgp_key(jenkins, config_index_path, reference_job_name)
    ej = {j.casefold() for j in tc.expected_poc_job_names(tc.TopologySelection.BOTH)}
    ev = {v.casefold() for v in tc.EXPECTED_TESTFARM_VIEWS}
    is_j, is_v = tc.is_allowed_poc_job, tc.is_allowed_poc_view
    poc_j, poc_v = tuple(filter(is_j, jobs)), tuple(sorted(filter(is_v, inv.views)))
    j_col = tuple(j for j in jobs if not is_j(j) and j.casefold() in ej)
    v_col = tuple(sorted(v for v in inv.views if not is_v(v) and v.casefold() in ev))
    execs = {lbl: int(inv.label_executors.get(lbl, 0)) for lbl in _ROLES}
    req = {p: inv.installed_plugins.get(p) for p in tc.REQUIRED_RUNTIME_PIPELINE_PLUGINS}
    opt = {p: inv.installed_plugins.get(p) for p in tc.OPTIONAL_UI_PIPELINE_PLUGINS}
    exec_ok = execs["buildagent"] >= 1 and execs["building_repository"] >= 1
    ssh_ok = req.get("publish-over-ssh") is not None and pgp is not False and crumb is not False
    fs_ok = not (inv.quieting_down or j_col or v_col) and exec_ok and ssh_ok
    pipe_ok = fs_ok and all(v is not None for v in req.values())
    head = (jenkins_url.rstrip("/"), inv.version, inv.quieting_down, crumb, len(jobs), len(queue))
    tail = (execs, j_col, v_col, poc_j, poc_v, req, opt, pgp, fs_ok, pipe_ok)
    rep = tc.ReadinessReport(*head, *tail)
    if artifact_store is not None:
        artifact_store.write_json("preflight.json", dataclasses.asdict(rep))
    return rep


def format_readiness_report(report: tc.ReadinessReport) -> str:
    r, miss = report, ", ".join(p for p, v in report.required_plugins.items() if v is None)
    views = (tc.format_view_url(r.jenkins_url, v) for v in tc.EXPECTED_TESTFARM_VIEWS)
    cols = f"jobs={len(r.non_poc_job_collisions)}, views={len(r.non_poc_view_collisions)}"
    lines = (
        f"=== Testfarm Option 1A Preflight ({r.jenkins_url}) ===",
        f"Version / Quiet : {r.jenkins_version or 'unknown'} / quiet={r.quieting_down}",
        f"Jobs / Queue    : {r.total_jobs} total, {r.queued_items} queued | Collisions: {cols}",
        f"Role Executors  : {dict(r.role_executors)} | Crumb={r.write_crumb_ok}, PGP={r.pgp_key_verified}",
        f"Missing Plugins : {miss or 'none'} | Optional: {dict(r.optional_plugins)}",
        f"Readiness       : poc_fs={r.poc_fs_ready}, poc_pipe={r.poc_pipe_ready}",
        *(f"Staging View    : {u}" for u in views),
    )
    return "\n".join(lines)
