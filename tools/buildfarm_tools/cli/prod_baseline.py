"""Thin read-only CLI entrypoint for profiling build.ros2.org lyrical release jobs."""

import argparse
import logging
import os
from collections.abc import Callable, MutableMapping, Sequence
from pathlib import Path

from buildfarm_tools.adapters.artifact_store import FilesystemArtifactStore
from buildfarm_tools.adapters.dotenv_loader import load_env_file
from buildfarm_tools.adapters.jenkins_adapter import JenkinsApiAdapter, JenkinsPort
from buildfarm_tools.adapters.logging_redactor import RedactingFilter, install_redacting_filter
from buildfarm_tools.core.deadline import DeadlineContext
from buildfarm_tools.orchestration.prod_baseline_flow import (
    DEFAULT_PROD_JENKINS_URL,
    collect_prod_baseline,
)

LOGGER = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="prod-baseline",
        description="Collect read-only ROS 2 lyrical baseline metrics from production Jenkins.",
    )
    parser.add_argument("--env-file", type=Path, default=None, help="Optional .env file path.")
    parser.add_argument("--jenkins-url", default=None, help="Production Jenkins URL.")
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/metrics"))
    parser.add_argument("--timeout-seconds", type=float, default=120.0)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--allow-unavailable", dest="allow_unavailable", action="store_true", default=True
    )
    mode.add_argument("--strict", dest="allow_unavailable", action="store_false")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: MutableMapping[str, str] | None = None,
    adapter_cls: Callable[..., JenkinsPort] = JenkinsApiAdapter,
) -> int:
    args = build_parser().parse_args(argv)
    redactor = RedactingFilter()
    install_redacting_filter(LOGGER, redactor)

    env: MutableMapping[str, str] = dict(os.environ) if environ is None else environ
    load_env_file(args.env_file, redactor=redactor, environ=env)

    jenkins_url = (
        args.jenkins_url or env.get("PROD_JENKINS_URL") or DEFAULT_PROD_JENKINS_URL
    ).strip()
    username = env.get("PROD_JENKINS_USERNAME", "").strip()
    token = env.get("PROD_JENKINS_TOKEN", "").strip()
    if token:
        redactor.register_secret(token)
    has_credentials = bool(username and token)

    ctx = DeadlineContext.from_timeout(args.timeout_seconds)
    artifact_store = FilesystemArtifactStore(args.output_dir, redactor=redactor)

    def _make_jenkins() -> JenkinsPort:
        return adapter_cls(
            jenkins_url,
            username=username,
            password=token,
            allow_mutation=False,
            timeout=ctx.remaining_seconds(),
            redactor=redactor,
        )

    summary = collect_prod_baseline(
        ctx,
        jenkins_factory=_make_jenkins if has_credentials else None,
        artifact_store=artifact_store,
        jenkins_url=jenkins_url,
        has_credentials=has_credentials,
        allow_unavailable=args.allow_unavailable,
    )
    LOGGER.info(
        "prod-baseline status=%s src=%d bin=%d sampled=%d",
        summary.status,
        summary.sourcedeb_job_count,
        summary.binarydeb_job_count,
        len(summary.sampled_builds),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
