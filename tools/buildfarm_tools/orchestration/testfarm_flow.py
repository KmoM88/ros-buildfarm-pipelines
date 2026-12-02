"""Test buildfarm (build.test.ros2.org) inventory, overlap check, and auth flows via jenkinsapi."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from buildfarm_tools.adapters.artifact_store import ArtifactStorePort
from buildfarm_tools.adapters.jenkins_adapter import JenkinsPort
from buildfarm_tools.core.deadline import DeadlineContext
from buildfarm_tools.core.models import TIER_1A_PACKAGES

DEFAULT_TEST_JENKINS_URL = "https://build.test.ros2.org"

REQUIRED_PIPELINE_PLUGINS: tuple[str, ...] = (
    "workflow-job",
    "workflow-cps",
    "workflow-basic-steps",
    "workflow-durable-task-step",
    "pipeline-groovy-lib",
    "pipeline-build-step",
    "pipeline-stage-step",
    "pipeline-stage-view",
    "credentials-binding",
)

DEFAULT_CANDIDATE_PREFIXES: tuple[str, ...] = (
    "Lsrc_uR__",
    "Lbin_uR64__",
    "Lrel_",
    "Lsrc_poc_fs_",
    "Lbin_poc_fs_",
    "Lrel_poc_fs_",
    "Lsrc_poc_pipe_",
    "Lbin_poc_pipe_",
    "Lrel_poc_pipe_",
)

_FAMILY_RE = re.compile(r"^([A-Za-z])(src|bin|rel|dev|pr|ci|doc)(?:_|$)")
_ROLE_LABELS: tuple[str, ...] = ("buildagent", "building_repository", "agent_on_jenkins")


@dataclass(frozen=True)
class PrefixCollisionReport:
    prefix: str
    match_count: int
    sample_matches: tuple[str, ...]


@dataclass(frozen=True)
class TestfarmInventorySummary:
    jenkins_url: str
    jenkins_version: str | None
    quieting_down: bool
    total_jobs: int
    queued_items: int
    views: tuple[str, ...]
    online_nodes: int
    total_nodes: int
    total_executors: int
    role_label_executors: dict[str, int]
    distro_letter_counts: dict[str, int]
    family_counts: dict[str, int]
    pipeline_plugins: dict[str, str | None]
    tier1a_exact_collisions: tuple[str, ...]
    prefix_reports: tuple[PrefixCollisionReport, ...]


def classify_jobs(job_names: Sequence[str]) -> tuple[dict[str, int], dict[str, int]]:
    by_letter: dict[str, int] = {}
    by_family: dict[str, int] = {}
    for name in job_names:
        if m := _FAMILY_RE.match(name):
            letter, fam = m.group(1).upper(), m.group(2).lower()
            by_letter[letter] = by_letter.get(letter, 0) + 1
            by_family[fam] = by_family.get(fam, 0) + 1
        else:
            by_letter["OTHER"] = by_letter.get("OTHER", 0) + 1
            by_family["other"] = by_family.get("other", 0) + 1
    return dict(sorted(by_letter.items())), dict(sorted(by_family.items()))


def check_prefix_collisions(
    job_names: Sequence[str], prefixes: Sequence[str], *, sample_limit: int = 5
) -> tuple[PrefixCollisionReport, ...]:
    sorted_jobs = sorted(job_names)
    reports: list[PrefixCollisionReport] = []
    for raw in prefixes:
        if not (prefix := raw.strip()):
            continue
        hits = [j for j in sorted_jobs if j.startswith(prefix)]
        reports.append(
            PrefixCollisionReport(
                prefix=prefix,
                match_count=len(hits),
                sample_matches=tuple(hits[:sample_limit]),
            )
        )
    return tuple(reports)


def inspect_testfarm(
    ctx: DeadlineContext,
    jenkins: JenkinsPort,
    *,
    jenkins_url: str = DEFAULT_TEST_JENKINS_URL,
    candidate_prefixes: Sequence[str] = DEFAULT_CANDIDATE_PREFIXES,
    artifact_store: ArtifactStorePort | None = None,
) -> TestfarmInventorySummary:
    ctx.check()
    job_names = sorted(jenkins.list_job_names())
    ctx.check()
    inv = jenkins.get_controller_inventory()
    ctx.check()
    queue = jenkins.get_queue_items()

    by_letter, by_family = classify_jobs(job_names)
    job_set = set(job_names)
    expected_tier1a = [
        *(f"Lsrc_uR__{p}__ubuntu_resolute__source" for p in TIER_1A_PACKAGES),
        *(f"Lbin_uR64__{p}__ubuntu_resolute_amd64__binary" for p in TIER_1A_PACKAGES),
    ]
    exact_hits = tuple(j for j in expected_tier1a if j in job_set)
    prefix_reports = check_prefix_collisions(job_names, candidate_prefixes)

    plugin_status = {plug: inv.installed_plugins.get(plug) for plug in REQUIRED_PIPELINE_PLUGINS}
    role_execs = {lbl: int(inv.label_executors.get(lbl, 0)) for lbl in _ROLE_LABELS}

    summary = TestfarmInventorySummary(
        jenkins_url=jenkins_url.rstrip("/"),
        jenkins_version=inv.version,
        quieting_down=inv.quieting_down,
        total_jobs=len(job_names),
        queued_items=len(queue),
        views=inv.views,
        online_nodes=inv.online_nodes,
        total_nodes=inv.total_nodes,
        total_executors=inv.total_executors,
        role_label_executors=role_execs,
        distro_letter_counts=by_letter,
        family_counts=by_family,
        pipeline_plugins=plugin_status,
        tier1a_exact_collisions=exact_hits,
        prefix_reports=prefix_reports,
    )
    if artifact_store is not None:
        artifact_store.write_json("inventory.json", summary)
    return summary


def format_inventory_report(summary: TestfarmInventorySummary) -> str:
    lines = [
        f"=== Test Buildfarm Inventory ({summary.jenkins_url}) ===",
        f"Jenkins Version : {summary.jenkins_version or 'unknown'}",
        f"Quieting Down   : {summary.quieting_down}",
        f"Total Jobs      : {summary.total_jobs} (Queue: {summary.queued_items})",
        (
            f"Nodes / Execs   : {summary.online_nodes}/{summary.total_nodes} online, "
            f"{summary.total_executors} total executors"
        ),
        "Role Executors  : "
        + ", ".join(f"{k}={v}" for k, v in summary.role_label_executors.items()),
        "Views           : " + (", ".join(summary.views) if summary.views else "(none)"),
        "",
        "--- Existing Jobs by Distro Prefix Letter ---",
    ]
    if summary.distro_letter_counts:
        lines.append("  " + ", ".join(f"{k}: {v}" for k, v in summary.distro_letter_counts.items()))
    else:
        lines.append("  (0 jobs)")
    lines.append("--- Existing Jobs by Family ---")
    if summary.family_counts:
        lines.append("  " + ", ".join(f"{k}: {v}" for k, v in summary.family_counts.items()))
    else:
        lines.append("  (0 jobs)")

    lines.extend(["", "--- Required Pipeline Plugins ---"])
    for plug, ver in summary.pipeline_plugins.items():
        mark = f"INSTALLED ({ver})" if ver else "MISSING"
        lines.append(f"  - {plug}: {mark}")

    lines.extend(["", "--- Overlap & Prefix Collision Check ---"])
    lines.append(
        f"  Exact 13-pkg lyrical resolute stock collisions: {len(summary.tier1a_exact_collisions)}"
    )
    for rep in summary.prefix_reports:
        sample = f" (e.g. {', '.join(rep.sample_matches[:3])})" if rep.sample_matches else ""
        status = "FREE" if rep.match_count == 0 else f"IN USE ({rep.match_count} jobs){sample}"
        lines.append(f"  - {rep.prefix:<18} -> {status}")
    return "\n".join(lines)
