"""Read-only production baseline workflow for profiling build.ros2.org lyrical jobs."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

from buildfarm_tools.adapters import ArtifactStorePort, JenkinsPort
from buildfarm_tools.core import (
    TIER_1A_PACKAGES,
    BuildRecord,
    DeadlineContext,
    JenkinsEndpointBlockedError,
    JenkinsOperationError,
    SafetyPolicy,
)

DEFAULT_PROD_JENKINS_URL: Final[str] = "https://build.ros2.org"
PROD_BASELINE_ARTIFACT: Final[str] = "prod_baseline.json"
LYRICAL_SOURCEDEB_PREFIX: Final[str] = "Lsrc_uR__"
LYRICAL_BINARYDEB_PREFIX: Final[str] = "Lbin_uR64__"


@dataclass(frozen=True)
class ProdBaselineSummary:
    status: str
    jenkins_url: str
    sourcedeb_job_count: int
    binarydeb_job_count: int
    sampled_builds: tuple[BuildRecord, ...] = ()
    note: str = ""


def _matches_package_job(job_name: str, prefix: str, package: str) -> bool:
    stem = f"{prefix}{package}"
    return job_name == stem or job_name.startswith(f"{stem}__")


def _persist(store: ArtifactStorePort, summary: ProdBaselineSummary) -> ProdBaselineSummary:
    store.write_json(PROD_BASELINE_ARTIFACT, summary)
    return summary


def collect_prod_baseline(
    ctx: DeadlineContext,
    *,
    jenkins_factory: Callable[[], JenkinsPort] | None,
    artifact_store: ArtifactStorePort,
    jenkins_url: str = DEFAULT_PROD_JENKINS_URL,
    has_credentials: bool,
    sample_packages: Sequence[str] = TIER_1A_PACKAGES[:3],
    allow_unavailable: bool = True,
) -> ProdBaselineSummary:
    ctx.check()
    SafetyPolicy.validate_jenkins_url(jenkins_url, allow_mutation=False)

    if not has_credentials or jenkins_factory is None:
        if not allow_unavailable:
            raise JenkinsOperationError("Missing PROD_JENKINS_USERNAME or PROD_JENKINS_TOKEN")
        note = "PROD_JENKINS_USERNAME or PROD_JENKINS_TOKEN unset; skipped live query."
        return _persist(
            artifact_store, ProdBaselineSummary("credentials_missing", jenkins_url, 0, 0, (), note)
        )

    try:
        jenkins = jenkins_factory()
        ctx.check()
        job_names = sorted(jenkins.list_job_names())
        src_jobs = [n for n in job_names if n.startswith(LYRICAL_SOURCEDEB_PREFIX)]
        bin_jobs = [n for n in job_names if n.startswith(LYRICAL_BINARYDEB_PREFIX)]
        sampled: list[BuildRecord] = []
        for pkg in sample_packages:
            for prefix, jobs in (
                (LYRICAL_SOURCEDEB_PREFIX, src_jobs),
                (LYRICAL_BINARYDEB_PREFIX, bin_jobs),
            ):
                for name in jobs:
                    if _matches_package_job(name, prefix, pkg):
                        ctx.check()
                        if recent := jenkins.get_recent_build_numbers(name, limit=1):
                            ctx.check()
                            sampled.append(jenkins.get_build_record(name, recent[0]))
    except JenkinsEndpointBlockedError as exc:
        if not allow_unavailable:
            raise
        note = f"Upstream Nginx block_api_endpoints returned HTTP 503: {exc}"
        return _persist(
            artifact_store, ProdBaselineSummary("endpoint_blocked_503", jenkins_url, 0, 0, (), note)
        )
    except JenkinsOperationError as exc:
        if not allow_unavailable:
            raise
        note = f"Production Jenkins unavailable: {exc}"
        return _persist(
            artifact_store, ProdBaselineSummary("unavailable", jenkins_url, 0, 0, (), note)
        )

    note = f"Sampled {len(sampled)} lyrical release builds across {len(sample_packages)} packages."
    summary = ProdBaselineSummary(
        "ok", jenkins_url, len(src_jobs), len(bin_jobs), tuple(sampled), note
    )
    return _persist(artifact_store, summary)


run_prod_baseline = collect_prod_baseline
