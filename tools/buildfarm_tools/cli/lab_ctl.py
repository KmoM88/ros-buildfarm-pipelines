"""Thin CLI entrypoint for headless local buildfarm lab bootstrap and job reconfiguration."""

import argparse
import configparser
import logging
import os
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from pathlib import Path

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from buildfarm_tools.orchestration.bootstrap_flow import (
    DEFAULT_LOCAL_JENKINS_URL,
    BootstrapFlow,
    BootstrapOptions,
    JobGeneratorRunner,
    default_job_generator_runner,
)

LOGGER = logging.getLogger(__name__)


def _load_ini_credentials(
    jenkins_url: str, jenkins_ini: Path | None, env: Mapping[str, str]
) -> tuple[str, str]:
    if jenkins_ini is not None and not jenkins_ini.is_file():
        raise FileNotFoundError(f"jenkins.ini not found: {jenkins_ini}")
    env_ini = Path(p) if (p := env.get("JENKINS_INI", "").strip()) else None
    defaults = (Path("artifacts/secrets/jenkins.ini"), Path.home() / ".buildfarm/jenkins.ini")
    candidates = (jenkins_ini,) if jenkins_ini else (*(c for c in (env_ini,) if c), *defaults)
    for path in candidates:
        if path.is_file():
            cfg = configparser.ConfigParser(interpolation=None)
            cfg.read(path, encoding="utf-8")
            sec_name = next((k for k in (jenkins_url, jenkins_url.rstrip("/")) if k in cfg), None)
            sec = cfg[sec_name] if sec_name else cfg.defaults()
            return sec.get("username", "").strip(), sec.get("password", "").strip()
    return "", ""


def _add_job_options(parser: argparse.ArgumentParser) -> None:
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--pipeline-jobs", dest="pipeline_jobs", action="store_true", default=False)
    mode.add_argument("--freestyle", dest="pipeline_jobs", action="store_false")
    parser.add_argument(
        "--orchestration-mode",
        choices=[m.value for m in core.OrchestrationMode],
        default=core.OrchestrationMode.REVERSE_TRIGGER.value,
    )
    parser.add_argument(
        "--docker-mode",
        choices=[m.value for m in core.DockerMode],
        default=core.DockerMode.BASELINE.value,
    )
    parser.add_argument("--docker-base-image-override", default=None)
    parser.add_argument("--prebaked-base-image", action="store_true", default=False)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="lab-ctl", description="Headless local buildfarm lab CLI")
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--workspace-root", type=Path, default=Path.cwd())
    p.add_argument("--secrets-dir", type=Path, default=None)
    p.add_argument("--jenkins-ini", type=Path, default=None)
    p.add_argument("--jenkins-url", default=None)
    p.add_argument("--timeout-seconds", type=float, default=1800.0)
    sub = p.add_subparsers(dest="command", required=True)
    _add_job_options(sub.add_parser("bootstrap"))
    sub.add_parser("wait-online").add_argument(
        "--cancel-quiet-down", action=argparse.BooleanOptionalAction, default=False
    )
    _add_job_options(sub.add_parser("reconfigure-jobs"))
    return p


def _options_from_args(args: argparse.Namespace) -> BootstrapOptions:
    return BootstrapOptions(
        pipeline_jobs=bool(args.pipeline_jobs),
        orchestration_mode=core.OrchestrationMode(args.orchestration_mode),
        docker_mode=core.DockerMode(args.docker_mode),
        docker_base_image_override=args.docker_base_image_override,
        prebaked_base_image=bool(args.prebaked_base_image),
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: MutableMapping[str, str] | None = None,
    jenkins_cls: Callable[..., adp.JenkinsPort] = adp.JenkinsApiAdapter,
    docker_factory: Callable[[], adp.DockerPort] = adp.ContainerDockerAdapter,
    secrets_factory: Callable[..., adp.SecretsPort] = adp.LocalSecretsProvisioner,
    job_generator_runner: JobGeneratorRunner = default_job_generator_runner,
) -> int:
    args = build_parser().parse_args(argv)
    redactor = adp.RedactingFilter()
    adp.install_redacting_filter(LOGGER, redactor)
    env: MutableMapping[str, str] = dict(os.environ) if environ is None else environ
    adp.load_env_file(args.env_file, redactor=redactor, environ=env)

    url = (args.jenkins_url or env.get("LOCAL_JENKINS_URL") or DEFAULT_LOCAL_JENKINS_URL).strip()
    core.SafetyPolicy.validate_jenkins_url(url, allow_mutation=True)
    workspace_root = args.workspace_root.resolve()
    secrets_dir = args.secrets_dir or (workspace_root / "artifacts/secrets")
    ini_path = args.jenkins_ini or (Path.home() / ".buildfarm/jenkins.ini")
    ctx = core.DeadlineContext.from_timeout(args.timeout_seconds)

    def _make_jenkins(user: str | None, pw: str | None) -> adp.JenkinsPort:
        if pw:
            redactor.register_secret(pw)
        return jenkins_cls(
            url,
            username=user or None,
            password=pw or None,
            allow_mutation=True,
            timeout=ctx.remaining_seconds(),
            redactor=redactor,
        )

    secrets_prov = secrets_factory(secrets_dir, jenkins_ini_path=ini_path, redactor=redactor)
    flow = BootstrapFlow(
        docker=docker_factory(),
        secrets_provisioner=secrets_prov,
        workspace_root=workspace_root,
        jenkins_factory=_make_jenkins,
        job_generator_runner=job_generator_runner,
        jenkins_url=url,
    )
    match args.command:
        case "bootstrap":
            opts = _options_from_args(args)
            flow.bootstrap(ctx, opts)
            LOGGER.info(
                "bootstrap complete pipeline_jobs=%s mode=%s", opts.pipeline_jobs, opts.docker_mode
            )
        case "wait-online":
            ini_u, ini_pw = _load_ini_credentials(url, args.jenkins_ini, env)
            user = env.get("LOCAL_JENKINS_USERNAME", "").strip() or ini_u
            pw = env.get("LOCAL_JENKINS_PASSWORD", "").strip() or ini_pw
            flow.jenkins = _make_jenkins(user, pw)
            flow.wait_online_and_lift_quiet_down(ctx, cancel_quiet_down=args.cancel_quiet_down)
            LOGGER.info("jenkins online cancel_quiet_down=%s", args.cancel_quiet_down)
        case "reconfigure-jobs":
            opts = _options_from_args(args)
            flow.reconfigure_jobs(ctx, opts)
            LOGGER.info("reconfigure-jobs complete pipeline_jobs=%s", opts.pipeline_jobs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
