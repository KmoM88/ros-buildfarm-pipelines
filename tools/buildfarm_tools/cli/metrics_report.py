"""Thin CLI entrypoint aggregating S1-S4 metrics into Iteration 1 & 2 Markdown reports."""

import argparse
import logging
import os
from collections.abc import Callable, MutableMapping, Sequence
from pathlib import Path

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from buildfarm_tools.orchestration.reporting_flow import (
    DEFAULT_ITER2_REPORT_PATH,
    DEFAULT_REPORT_PATH,
    ReportingFlow,
)

LOGGER = logging.getLogger(__name__)
_SECRET_KEYS = ("TOKEN", "PASSWORD", "SECRET", "KEY", "CREDENTIAL")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="metrics-report", description="S1-S4 Markdown report CLI")
    p.add_argument("--iteration", type=int, choices=(1, 2), default=1)
    p.add_argument("--metrics-dir", "--input-dir", type=Path, default=Path("artifacts/metrics"))
    p.add_argument("--output", "--output-path", type=Path, default=None)
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--timeout-seconds", type=float, default=60.0)
    return p


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: MutableMapping[str, str] | None = None,
    store_factory: Callable[..., adp.ArtifactStorePort] = adp.FilesystemArtifactStore,
) -> int:
    args = build_parser().parse_args(argv)
    redactor = adp.RedactingFilter()
    adp.install_redacting_filter(LOGGER, redactor)
    env: MutableMapping[str, str] = dict(os.environ) if environ is None else environ
    adp.load_env_file(args.env_file, redactor=redactor, environ=env)
    for key, val in env.items():
        if val and any(tok in key.upper() for tok in _SECRET_KEYS):
            redactor.register_secret(val)

    ctx = core.DeadlineContext.from_timeout(args.timeout_seconds)
    default_out = DEFAULT_ITER2_REPORT_PATH if args.iteration == 2 else DEFAULT_REPORT_PATH
    out_path = (args.output or Path(default_out)).resolve()
    metrics_store = store_factory(args.metrics_dir.resolve(), redactor=redactor)
    report_store = store_factory(out_path.parent, redactor=redactor)
    flow = ReportingFlow(metrics_store, report_store=report_store, redactor=redactor)
    res = flow.generate_report(ctx, output_path=out_path.name, iteration=args.iteration)
    LOGGER.info("report=%s waves=%d", res.output_path, len(res.bundle.waves))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
