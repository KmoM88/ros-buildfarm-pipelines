"""Thin CLI entrypoint for automated Scenarios S1-S4 steady-state and chaos benchmarks."""

import argparse
import logging
import os
from collections.abc import Callable, MutableMapping, Sequence
from pathlib import Path

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from buildfarm_tools.cli.lab_ctl import _add_job_options, _load_ini_credentials
from buildfarm_tools.orchestration.bootstrap_flow import (
    DEFAULT_LOCAL_JENKINS_URL,
    BootstrapFlow,
    JobGeneratorRunner,
    default_job_generator_runner,
)
from buildfarm_tools.orchestration.experiment_runner import ExperimentConfig, ExperimentRunner
from buildfarm_tools.orchestration.storage_manager import StorageManager

LOGGER = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="chaos-runner", description="Automated S1-S4 chaos runner CLI")
    p.add_argument("--scenario", choices=("S1", "S2", "S3", "S4", "all"), required=True)
    _add_job_options(p)
    p.add_argument("--label", default="")
    p.add_argument("--reconfigure", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--min-running", type=int, default=2)
    p.add_argument("--min-queued", type=int, default=3)
    p.add_argument("--timeout-seconds", type=float, default=3600.0)
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--workspace-root", type=Path, default=Path.cwd())
    p.add_argument("--secrets-dir", type=Path, default=None)
    p.add_argument("--jenkins-ini", type=Path, default=None)
    p.add_argument("--jenkins-url", default=None)
    p.add_argument("--output-dir", type=Path, default=Path("artifacts/metrics"))
    return p


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: MutableMapping[str, str] | None = None,
    jenkins_cls: Callable[..., adp.JenkinsPort] = adp.JenkinsApiAdapter,
    docker_factory: Callable[[], adp.DockerPort] = adp.ContainerDockerAdapter,
    reprepro_factory: Callable[[adp.DockerPort], adp.RepreproPort] = adp.ContainerRepreproAdapter,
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
    ws = args.workspace_root.resolve()
    ctx = core.DeadlineContext.from_timeout(args.timeout_seconds)
    secrets_prov = secrets_factory(
        args.secrets_dir or (ws / "artifacts/secrets"),
        jenkins_ini_path=args.jenkins_ini or (Path.home() / ".buildfarm/jenkins.ini"),
        redactor=redactor,
    )
    ini_u, ini_pw = _load_ini_credentials(url, args.jenkins_ini, env)
    user = env.get("LOCAL_JENKINS_USERNAME", "").strip() or ini_u
    pw = env.get("LOCAL_JENKINS_PASSWORD", "").strip() or ini_pw
    if not (user and pw):
        prov = secrets_prov.provision(ctx, jenkins_url=url)
        user, pw = prov.admin_username, prov.admin_password
    if pw:
        redactor.register_secret(pw)

    docker = docker_factory()
    jenkins = jenkins_cls(
        url,
        username=user or None,
        password=pw or None,
        allow_mutation=True,
        timeout=ctx.remaining_seconds(),
        redactor=redactor,
    )
    reprepro = reprepro_factory(docker)
    store = adp.FilesystemArtifactStore(args.output_dir, redactor=redactor)
    storage = StorageManager(jenkins, docker, reprepro, store)
    bootstrap = BootstrapFlow(docker, secrets_prov, ws, jenkins, None, job_generator_runner, url)
    runner = ExperimentRunner(jenkins, docker, reprepro, storage, store, bootstrap)
    cfg = ExperimentConfig(
        bool(args.pipeline_jobs),
        core.OrchestrationMode(args.orchestration_mode),
        core.DockerMode(args.docker_mode),
        args.label,
        args.min_running,
        args.min_queued,
        bool(args.reconfigure),
    )
    for sc in ("S1", "S2", "S3", "S4") if args.scenario == "all" else (args.scenario,):
        if sc == "S1":
            s1 = runner.run_s1(ctx, cfg)
            LOGGER.info("S1 label=%s ok=%d/%d", s1.label, s1.succeeded_count, s1.package_count)
        elif sc == "S2":
            s2 = runner.run_s2(ctx, cfg)
            LOGGER.info("S2 label=%s survived=%.1f%%", s2.label, s2.in_flight_survival_rate)
        elif sc == "S3":
            s3 = runner.run_s3(ctx, cfg)
            LOGGER.info("S3 label=%s survived=%.1f%%", s3.label, s3.in_flight_survival_rate)
        else:
            _, post = runner.run_s4(ctx)
            LOGGER.info("S4 anon=%d ok=%s", post.anonymous_volumes, post.reprepro_integrity_ok)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
