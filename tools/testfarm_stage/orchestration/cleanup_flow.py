"""Drain-gated slice APT cleanup and confirm-guarded PoC job/view teardown."""

from collections.abc import Callable

from buildfarm_tools.adapters.jenkins_adapter import JenkinsPort
from buildfarm_tools.core.deadline import DeadlineContext
from buildfarm_tools.core.errors import JenkinsOperationError, SafetyViolationError
from buildfarm_tools.core.models import BuildRecord
from testfarm_stage.adapters.view_manager import ViewManagerPort
from testfarm_stage.core import naming_policy as np
from testfarm_stage.core.models import TopologySelection


def wait_for_poc_repo_jobs_idle(
    ctx: DeadlineContext, jenkins: JenkinsPort, *, poll_seconds: float = 5.0
) -> None:
    if poll_seconds <= 0:
        raise ValueError(f"poll_seconds must be > 0, got {poll_seconds}")
    while True:
        ctx.check()
        queued = {q.job_name for q in jenkins.get_queue_items()}
        busy = any(job in queued for job in np.POC_REPO_MUTATION_JOBS)
        for job in np.POC_REPO_MUTATION_JOBS:
            try:
                st = jenkins.get_job_state(job)
                busy = busy or st.running or st.queued
            except JenkinsOperationError:
                continue
        if not busy:
            return
        ctx.sleep(poll_seconds)


def clean_slice_apt(
    ctx: DeadlineContext,
    jenkins: JenkinsPort,
    *,
    jenkins_url: str = np.CANONICAL_TESTFARM_JENKINS_URL,
    poll_seconds: float = 5.0,
    output_fn: Callable[[str], None] = print,
) -> BuildRecord:
    wait_for_poc_repo_jobs_idle(ctx, jenkins, poll_seconds=poll_seconds)
    job = np.CLEAN_SLICE_JOB_NAME
    baseline = jenkins.get_job_state(job).last_build_number or 0
    (ctx.check(), jenkins.invoke_job(job))
    output_fn(f"Triggered {job}: {np.format_job_url(jenkins_url, job)}")
    while True:
        ctx.check()
        st = jenkins.get_job_state(job)
        if (num := st.last_build_number or 0) > baseline and not st.running:
            record = jenkins.get_build_record(job, num)
            if record.status.upper() != "RUNNING":
                break
        ctx.sleep(poll_seconds)
    url = np.format_build_url(jenkins_url, job, record.build_number)
    output_fn(f"Finished {job} #{record.build_number} ({record.status}): {url}")
    if record.status != "SUCCESS":
        raise JenkinsOperationError(f"{job} #{record.build_number} failed ({record.status}): {url}")
    return record


def teardown_poc_resources(
    ctx: DeadlineContext,
    jenkins: JenkinsPort,
    view_manager: ViewManagerPort,
    *,
    topology: TopologySelection = TopologySelection.BOTH,
    confirm: bool = False,
    output_fn: Callable[[str], None] = print,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if confirm is not True:
        raise SafetyViolationError("teardown_poc_resources requires confirm=True")
    mode = TopologySelection(topology)
    wait_for_poc_repo_jobs_idle(ctx, jenkins)
    live_j, live_v = set(jenkins.list_job_names()), set(view_manager.list_view_names())
    exp_j = np.expected_poc_job_names(mode, include_clean_job=(mode is TopologySelection.BOTH))
    del_j = [j for j in exp_j if j in live_j]
    del_v = [v for v in np.expected_poc_view_names(mode) if v in live_v]
    if not (all(map(np.is_allowed_poc_job, del_j)) and all(map(np.is_allowed_poc_view, del_v))):
        raise SafetyViolationError("Disallowed non-PoC resource in teardown set")
    for j in del_j:
        (ctx.check(), jenkins.delete_job(j))
    for v in del_v:
        (ctx.check(), view_manager.delete_view(v))
    output_fn(f"Torn down {len(del_j)} jobs and {len(del_v)} views ({mode.value})")
    return tuple(del_j), tuple(del_v)
