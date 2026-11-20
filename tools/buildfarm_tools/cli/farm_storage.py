"""Thin CLI entrypoint for local buildfarm storage reclamation and watermark enforcement."""

import argparse
import configparser
import logging
import os
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from pathlib import Path
from typing import Any, Final

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from buildfarm_tools.orchestration.storage_manager import StorageManager

LOGGER = logging.getLogger(__name__)
DEFAULT_LOCAL_JENKINS_URL: Final[str] = "http://jenkins:8080"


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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="farm-storage", description="Safe local buildfarm storage CLI")
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--jenkins-ini", type=Path, default=None)
    p.add_argument("--jenkins-url", default=None)
    p.add_argument("--output-dir", type=Path, default=Path("artifacts/metrics"))
    p.add_argument("--timeout-seconds", type=float, default=300.0)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    pr = sub.add_parser("prune")
    pr.add_argument("--mode", choices=("warm-preserve", "cold-reset"), default="warm-preserve")
    pr.add_argument("--keep-last", type=int, default=10)
    pr.add_argument("--max-age-minutes", type=int, default=60)
    sub.add_parser("reset-wave").add_argument("--pattern", default="ros-lyrical-*")
    sub.add_parser("prune-jenkins-builds").add_argument("--keep-last", type=int, default=10)
    sub.add_parser("enforce-watermarks")
    return p


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: MutableMapping[str, str] | None = None,
    jenkins_cls: Callable[..., adp.JenkinsPort] = adp.JenkinsApiAdapter,
    docker_factory: Callable[[], adp.DockerPort] = adp.ContainerDockerAdapter,
    reprepro_factory: Callable[[adp.DockerPort], adp.RepreproPort] = adp.ContainerRepreproAdapter,
) -> int:
    args = build_parser().parse_args(argv)
    redactor = adp.RedactingFilter()
    adp.install_redacting_filter(LOGGER, redactor)
    env: MutableMapping[str, str] = dict(os.environ) if environ is None else environ
    adp.load_env_file(args.env_file, redactor=redactor, environ=env)

    url = (args.jenkins_url or env.get("LOCAL_JENKINS_URL") or DEFAULT_LOCAL_JENKINS_URL).strip()
    core.SafetyPolicy.validate_jenkins_url(url, allow_mutation=True)
    ini_u, ini_pw = _load_ini_credentials(url, args.jenkins_ini, env)
    user = env.get("LOCAL_JENKINS_USERNAME", "").strip() or ini_u
    pw = env.get("LOCAL_JENKINS_PASSWORD", "").strip() or ini_pw
    if pw:
        redactor.register_secret(pw)

    ctx = core.DeadlineContext.from_timeout(args.timeout_seconds)
    docker = docker_factory()
    j_kw: dict[str, Any] = {
        "username": user or None,
        "password": pw or None,
        "allow_mutation": True,
        "timeout": ctx.remaining_seconds(),
        "redactor": redactor,
    }
    mgr = StorageManager(
        jenkins=jenkins_cls(url, **j_kw),
        docker=docker,
        reprepro=reprepro_factory(docker),
        artifact_store=adp.FilesystemArtifactStore(args.output_dir, redactor=redactor),
    )
    match args.command:
        case "status":
            snap = mgr.snapshot_storage(ctx, label="status", persist=True)
            LOGGER.info("status anon=%d ok=%s", snap.anonymous_volumes, snap.reprepro_integrity_ok)
        case "prune":
            mgr.prune_all(
                ctx, args.mode, keep_last=args.keep_last, max_age_minutes=args.max_age_minutes
            )
        case "reset-wave":
            mgr.reset_apt_wave(ctx, pattern=args.pattern)
        case "prune-jenkins-builds":
            mgr.prune_jenkins_builds(ctx, keep_last=args.keep_last)
        case "enforce-watermarks":
            dec = mgr.enforce_watermarks(ctx)
            LOGGER.info("watermarks level=%s free_bytes=%d", dec.level, dec.free_bytes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
