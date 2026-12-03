"""CLI entrypoint for Option 1A staging on build.test.ros2.org via jenkinsapi."""

import argparse
import logging
import os
from collections.abc import Callable, MutableMapping, Sequence
from pathlib import Path
from typing import Any

from buildfarm_tools import adapters as adp
from buildfarm_tools.core.deadline import DeadlineContext
from buildfarm_tools.core.errors import SafetyViolationError
from buildfarm_tools.core.safety_policy import SafetyPolicy
from testfarm_stage import adapters as st_adp
from testfarm_stage import orchestration as orch
from testfarm_stage.core import naming_policy as np
from testfarm_stage.core.models import TopologySelection

LOGGER = logging.getLogger(__name__)
_SECRET_TOKENS = ("TOKEN", "PASSWORD", "SECRET", "KEY", "CREDENTIAL")
_TOPOLOGIES, _WAVES = ("poc_fs", "poc_pipe", "both"), ("sourcedeb", "binary-wave-3")


class _OfflineGuard:
    def __getattr__(self, name: str) -> Any:
        raise SafetyViolationError(f"Offline dry-run blocked Jenkins access: {name}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="testfarm-stage", description="Option 1A testfarm CLI.")
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--jenkins-url", default=None)
    p.add_argument("--output-dir", type=Path, default=Path("artifacts/testfarm"))
    p.add_argument("--timeout-seconds", type=float, default=1800.0)
    sub = p.add_subparsers(dest="command", required=True)
    sp = sub.add_parser("preflight")
    for flg in ("--check-write-crumb", "--require-pipeline-ready"):
        sp.add_argument(flg, action="store_true")
    sp.add_argument("--config-index-path", type=Path, default=None)
    sd, st = sub.add_parser("deploy"), sub.add_parser("teardown")
    for sub_p, flg in ((sd, "--dry-run"), (st, "--confirm")):
        sub_p.add_argument("--topology", choices=_TOPOLOGIES, default="both")
        sub_p.add_argument(flg, action="store_true")
    sd.add_argument("--ros-buildfarm-dir", type=Path, default=st_adp.DEFAULT_TESTFARM_ROSBF_DIR)
    sd.add_argument("--config-dir", type=Path, default=st_adp.DEFAULT_TESTFARM_CONFIG_DIR)
    s1 = sub.add_parser("run-s1")
    s1.add_argument("--topology", choices=_TOPOLOGIES, default="both")
    s1.add_argument("--poll-seconds", type=float, default=10.0)
    sub.add_parser("clean-apt").add_argument("--poll-seconds", type=float, default=5.0)
    ss2 = sub.add_parser("monitor-s2")
    ss2.add_argument("--topology", choices=("poc_fs", "poc_pipe"), default="poc_pipe")
    ss2.add_argument("--target-wave", choices=_WAVES, default="binary-wave-3")
    for flg in ("--no-trigger", "--no-clean", "--trigger-restart", "--auto-cancel-quiet-down"):
        ss2.add_argument(flg, action="store_true")
    ss2.add_argument("--poll-seconds", type=float, default=10.0)
    sub.add_parser("report").add_argument(
        "--report-path", type=Path, default=orch.DEFAULT_STAGE1_REPORT_PATH
    )
    return p


def _pick(env: MutableMapping[str, str], *keys: str) -> str:
    return next((v.strip() for k in keys if (v := env.get(k)) and v.strip()), "")


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: MutableMapping[str, str] | None = None,
    adapter_cls: Callable[..., adp.JenkinsPort] = adp.JenkinsApiAdapter,
    view_manager_cls: Callable[..., st_adp.ViewManagerPort] = st_adp.JenkinsApiViewManager,
    renderer_cls: Callable[..., st_adp.StageXmlRendererPort] = st_adp.SubprocessStageXmlRenderer,
) -> int:
    args, redactor = build_parser().parse_args(argv), adp.RedactingFilter()
    cmd, fb = str(args.command), environ is None
    adp.install_redacting_filter(LOGGER, redactor)
    env: MutableMapping[str, str] = dict(os.environ) if fb else environ  # type: ignore[assignment]
    adp.load_env_file(args.env_file, redactor=redactor, allow_workspace_fallback=fb, environ=env)
    for k, v in env.items():
        if v and any(t in k.upper() for t in _SECRET_TOKENS):
            redactor.register_secret(v)
    def_url = _pick(env, "TEST_BUILDFARM_URL", "TEST_JENKINS_URL", "JENKINS_URL")
    url = (args.jenkins_url or def_url or np.CANONICAL_TESTFARM_JENKINS_URL).strip()
    user = _pick(env, "TEST_BUILDFARM_USER", "TEST_JENKINS_USERNAME", "TEST_JENKINS_USER")
    tok = _pick(env, "TEST_BUILDFARM_TOKEN", "TEST_JENKINS_TOKEN", "TEST_JENKINS_PASSWORD")
    (redactor.register_secret(tok) if tok else None)
    store = adp.FilesystemArtifactStore(args.output_dir, redactor=redactor)
    emit = lambda msg: print(redactor.scrub(str(msg)))
    if cmd == "report":
        orch.generate_stage1_report(store, jenkins_url=url, report_path=args.report_path)
        emit(f"Generated Stage 1 report: {args.report_path}")
        return 0
    ctx = DeadlineContext.from_timeout(args.timeout_seconds)
    io_kw: dict[str, Any] = {"jenkins_url": url, "artifact_store": store, "output_fn": emit}
    topo = TopologySelection(getattr(args, "topology", "both"))
    if cmd == "deploy" and args.dry_run:
        (SafetyPolicy.validate_jenkins_url(url, allow_mutation=False), g := _OfflineGuard())
        rdr = renderer_cls(ros_buildfarm_dir=args.ros_buildfarm_dir, config_dir=args.config_dir)
        orch.deploy_topology(ctx, g, g, rdr, topology=topo, dry_run=True, **io_kw)  # type: ignore[arg-type]
        return 0
    allow_mut = bool(args.check_write_crumb) if cmd == "preflight" else True
    SafetyPolicy.validate_jenkins_url(url, allow_mutation=allow_mut)
    need_c = cmd == "teardown" and not args.confirm
    if need_c or not user or not tok:
        emit(f"ERROR: {'teardown requires --confirm' if need_c else 'Missing credentials'}")
        return 2
    pfxs = np.ALLOWED_TESTFARM_JOB_PREFIXES if allow_mut else ()
    admin_opt = bool(getattr(args, "trigger_restart", False)) or bool(
        getattr(args, "auto_cancel_quiet_down", False)
    )
    a_kw: dict[str, Any] = {"username": user, "password": tok, "allow_mutation": allow_mut}
    a_kw |= {"timeout": min(60.0, ctx.remaining_seconds()), "redactor": redactor}
    if admin_opt:
        a_kw["allow_controller_admin"] = True
    jk = adapter_cls(url, allowed_mutation_prefixes=pfxs, **a_kw)
    pf_kw: dict[str, Any] = {"jenkins_url": url, "artifact_store": store}
    if cmd == "preflight":
        crumb, idx = args.check_write_crumb, args.config_index_path
        rep = orch.run_preflight(ctx, jk, check_write_crumb=crumb, config_index_path=idx, **pf_kw)
        emit(orch.format_readiness_report(rep))
        cols = bool(rep.non_poc_job_collisions or rep.non_poc_view_collisions)
        bad = cols or rep.write_crumb_ok is False or rep.pgp_key_verified is False
        return 1 if (bad or (args.require_pipeline_ready and not rep.poc_pipe_ready)) else 0
    if cmd == "deploy":
        idx = c if (c := args.config_dir / "index.yaml").is_file() else None
        rep = orch.run_preflight(ctx, jk, check_write_crumb=True, config_index_path=idx, **pf_kw)
        rdr = renderer_cls(ros_buildfarm_dir=args.ros_buildfarm_dir, config_dir=args.config_dir)
        vm = view_manager_cls(jk)
        orch.deploy_topology(ctx, jk, vm, rdr, topology=topo, readiness=rep, **io_kw)
        return 0
    poll_s = getattr(args, "poll_seconds", 5.0)
    if cmd == "run-s1":
        orch.run_s1(ctx, jk, topology=topo, poll_seconds=poll_s, **io_kw)
    elif cmd == "monitor-s2":
        s2_kw = {
            "topology": topo,
            "target_wave": args.target_wave,
            "trigger_wave": not args.no_trigger,
            "trigger_restart": bool(args.trigger_restart),
            "auto_cancel_quiet_down": bool(args.auto_cancel_quiet_down),
        }
        cln = not args.no_clean
        orch.monitor_s2(ctx, jk, clean_before_trigger=cln, poll_seconds=poll_s, **s2_kw, **io_kw)
    elif cmd == "clean-apt":
        orch.clean_slice_apt(ctx, jk, jenkins_url=url, poll_seconds=poll_s, output_fn=emit)
    else:
        vm = view_manager_cls(jk)
        orch.teardown_poc_resources(ctx, jk, vm, topology=topo, confirm=True, output_fn=emit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
