"""Option 1A pre-flight controller readiness, collision, plugin, and PGP key checks."""

import dataclasses
from pathlib import Path

import yaml

from buildfarm_tools.adapters.artifact_store import ArtifactStorePort
from buildfarm_tools.adapters.jenkins_adapter import JenkinsPort
from buildfarm_tools.core.deadline import DeadlineContext
from buildfarm_tools.core.errors import JenkinsOperationError
from testfarm_stage.core import naming_policy as np
from testfarm_stage.core.models import ReadinessReport, TopologySelection

_ROLES = ("buildagent", "building_repository", "agent_on_jenkins")


def _check_write_crumb(jenkins: JenkinsPort) -> bool:
    try:
        if callable(fn := getattr(jenkins, "verify_write_crumb", None)):
            return bool(fn())
        if callable(cfn := getattr(getattr(jenkins, "requester", None), "_get_crumb_data", None)):
            return bool(cfn())
    except JenkinsOperationError:
        return False
    return bool(getattr(jenkins, "allow_mutation", True))


def _verify_pgp_key(jenkins: JenkinsPort, index_path: Path | None, ref_job: str) -> bool | None:
    if index_path is None or not index_path.is_file():
        return None
    try:
        ref_xml = jenkins.get_job_config(ref_job)
    except JenkinsOperationError:
        return None
    raw = yaml.safe_load(index_path.read_text(encoding="utf-8")) or {}
    if not (keys := (raw.get("prerequisites") or {}).get("debian_repository_keys") or []):
        return False
    raw_lines = (ln.strip() for ln in str(keys[0]).splitlines())
    lines = [s for s in raw_lines if s and not s.startswith("-----") and ":" not in s]
    b, compact = "".join(lines), "".join(ref_xml.split())
    return bool(b) and (b in compact or all(x in ref_xml for x in lines))


def run_preflight(
    ctx: DeadlineContext,
    jenkins: JenkinsPort,
    *,
    jenkins_url: str = np.CANONICAL_TESTFARM_JENKINS_URL,
    check_write_crumb: bool = False,
    config_index_path: Path | None = None,
    reference_job_name: str = "Rsrc_uR__ament_package__ubuntu_resolute__source",
    artifact_store: ArtifactStorePort | None = None,
) -> ReadinessReport:
    (ctx.check(), jobs := sorted(jenkins.list_job_names()))
    (ctx.check(), inv := jenkins.get_controller_inventory())
    (ctx.check(), queue := jenkins.get_queue_items())
    crumb = _check_write_crumb(jenkins) if check_write_crumb else None
    pgp = _verify_pgp_key(jenkins, config_index_path, reference_job_name)
    ej = {j.casefold() for j in np.expected_poc_job_names(TopologySelection.BOTH)}
    ev = {v.casefold() for v in np.EXPECTED_TESTFARM_VIEWS}
    is_j, is_v = np.is_allowed_poc_job, np.is_allowed_poc_view
    poc_j, poc_v = tuple(filter(is_j, jobs)), tuple(sorted(filter(is_v, inv.views)))
    j_col = tuple(j for j in jobs if not is_j(j) and j.casefold() in ej)
    v_col = tuple(sorted(v for v in inv.views if not is_v(v) and v.casefold() in ev))
    execs = {lbl: int(inv.label_executors.get(lbl, 0)) for lbl in _ROLES}
    req = {p: inv.installed_plugins.get(p) for p in np.REQUIRED_RUNTIME_PIPELINE_PLUGINS}
    opt = {p: inv.installed_plugins.get(p) for p in np.OPTIONAL_UI_PIPELINE_PLUGINS}
    exec_ok = execs["buildagent"] >= 1 and execs["building_repository"] >= 1
    ssh_ok = req.get("publish-over-ssh") is not None and pgp is not False and crumb is not False
    fs_ok = not (inv.quieting_down or j_col or v_col) and exec_ok and ssh_ok
    pipe_ok = fs_ok and all(v is not None for v in req.values())
    head = (jenkins_url.rstrip("/"), inv.version, inv.quieting_down, crumb, len(jobs), len(queue))
    rep = ReadinessReport(*head, execs, j_col, v_col, poc_j, poc_v, req, opt, pgp, fs_ok, pipe_ok)
    if artifact_store is not None:
        artifact_store.write_json("preflight.json", dataclasses.asdict(rep))
    return rep


def format_readiness_report(report: ReadinessReport) -> str:
    r, miss = report, [p for p, v in report.required_plugins.items() if v is None]
    views = (np.format_view_url(r.jenkins_url, v) for v in np.EXPECTED_TESTFARM_VIEWS)
    cols = f"jobs={len(r.non_poc_job_collisions)}, views={len(r.non_poc_view_collisions)}"
    return "\n".join(
        [
            f"=== Testfarm Option 1A Preflight ({r.jenkins_url}) ===",
            f"Version / Quiet : {r.jenkins_version or 'unknown'} / quiet={r.quieting_down}",
            f"Jobs / Queue    : {r.total_jobs} total, {r.queued_items} queued | Collisions: {cols}",
            f"Role Executors  : {dict(r.role_executors)} | Crumb={r.write_crumb_ok}, PGP={r.pgp_key_verified}",
            f"Missing Plugins : {', '.join(miss) if miss else 'none'} | Optional: {dict(r.optional_plugins)}",
            f"Readiness       : poc_fs={r.poc_fs_ready}, poc_pipe={r.poc_pipe_ready}",
            *(f"Staging View    : {u}" for u in views),
        ]
    )
