"""CLI helper to connect to build.test.ros2.org via jenkinsapi and check job/plugin overlap."""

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
from buildfarm_tools.orchestration.testfarm_flow import (
    DEFAULT_CANDIDATE_PREFIXES,
    DEFAULT_TEST_JENKINS_URL,
    check_prefix_collisions,
    format_inventory_report,
    inspect_testfarm,
)

LOGGER = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="testfarm-ctl",
        description="Connect to build.test.ros2.org via jenkinsapi (zero curl/requests).",
    )
    parser.add_argument("--env-file", type=Path, default=None, help="Optional .env file path.")
    parser.add_argument("--jenkins-url", default=None, help="Override TEST_JENKINS_URL.")
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/testfarm"))
    parser.add_argument("--timeout-seconds", type=float, default=60.0)

    sub = parser.add_subparsers(dest="command")
    p_ins = sub.add_parser("inspect", help="Inspect current jobs, views, nodes, plugins & overlap.")
    p_ins.add_argument(
        "--check-prefix",
        action="append",
        default=[],
        help="Additional candidate job prefix to test for collisions (repeatable).",
    )

    p_ov = sub.add_parser("check-overlap", help="Fail (exit 1) if any job matches given prefix(es).")
    p_ov.add_argument("--prefix", action="append", required=True, help="Prefix to verify is unused.")

    p_auth = sub.add_parser("verify-auth", help="Verify credentials (and optional CSRF crumb).")
    p_auth.add_argument(
        "--check-write-crumb",
        action="store_true",
        help="Also verify authenticated CSRF crumb retrieval in mutation-capable mode.",
    )
    return parser


def _resolve_credentials(env: MutableMapping[str, str]) -> tuple[str, str, str]:
    url = (
        env.get("TEST_BUILDFARM_URL")
        or env.get("TEST_JENKINS_URL")
        or env.get("JENKINS_URL")
        or DEFAULT_TEST_JENKINS_URL
    ).strip()
    user = (
        env.get("TEST_BUILDFARM_USER")
        or env.get("TEST_JENKINS_USERNAME")
        or env.get("TEST_JENKINS_USER")
        or ""
    ).strip()
    token = (
        env.get("TEST_BUILDFARM_TOKEN")
        or env.get("TEST_JENKINS_TOKEN")
        or env.get("TEST_JENKINS_PASSWORD")
        or ""
    ).strip()
    return url, user, token


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: MutableMapping[str, str] | None = None,
    adapter_cls: Callable[..., JenkinsPort] = JenkinsApiAdapter,
) -> int:
    args = build_parser().parse_args(argv)
    cmd = args.command or "inspect"

    redactor = RedactingFilter()
    install_redacting_filter(LOGGER, redactor)
    env: MutableMapping[str, str] = dict(os.environ) if environ is None else environ
    load_env_file(args.env_file, redactor=redactor, environ=env)

    default_url, username, token = _resolve_credentials(env)
    jenkins_url = (args.jenkins_url or default_url).strip()
    if token:
        redactor.register_secret(token)
    if not username or not token:
        LOGGER.error(
            "Missing credentials: set TEST_BUILDFARM_USER and TEST_BUILDFARM_TOKEN in .env"
        )
        print(
            "ERROR: Missing credentials. Set TEST_BUILDFARM_USER and TEST_BUILDFARM_TOKEN in .env"
        )
        return 2

    ctx = DeadlineContext.from_timeout(args.timeout_seconds)
    want_write_crumb = bool(cmd == "verify-auth" and getattr(args, "check_write_crumb", False))
    jenkins = adapter_cls(
        jenkins_url,
        username=username,
        password=token,
        allow_mutation=want_write_crumb,
        timeout=ctx.remaining_seconds(),
        redactor=redactor,
    )

    if cmd == "verify-auth":
        jobs = jenkins.list_job_names()
        crumb_ok = True
        if want_write_crumb and hasattr(jenkins, "requester"):
            crumb_ok = bool(jenkins.requester._get_crumb_data())
        print(
            f"OK: Connected to {jenkins_url} via jenkinsapi "
            f"(visible_jobs={len(jobs)}, write_crumb={crumb_ok if want_write_crumb else 'skipped'})"
        )
        return 0

    if cmd == "check-overlap":
        reports = check_prefix_collisions(jenkins.list_job_names(), args.prefix)
        collisions = [r for r in reports if r.match_count > 0]
        for rep in reports:
            state = "FREE" if rep.match_count == 0 else f"COLLISION ({rep.match_count} jobs)"
            print(f"{rep.prefix}: {state}")
        return 1 if collisions else 0

    extra = tuple(getattr(args, "check_prefix", ()) or ())
    prefixes = tuple(dict.fromkeys((*DEFAULT_CANDIDATE_PREFIXES, *extra)))
    store = FilesystemArtifactStore(args.output_dir, redactor=redactor)
    summary = inspect_testfarm(
        ctx, jenkins, jenkins_url=jenkins_url, candidate_prefixes=prefixes, artifact_store=store
    )
    print(redactor.scrub(format_inventory_report(summary)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
