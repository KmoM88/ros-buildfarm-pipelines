"""Option 1A testfarm job/view naming policy, prefix allowlists, and clickable URL helpers."""

from urllib.parse import quote

from buildfarm_tools.core.models import TIER_1A_PACKAGES
from testfarm_stage.core.models import TopologySelection

CANONICAL_TESTFARM_JENKINS_URL = "https://build.test.ros2.org"
CANONICAL_TESTFARM_CONFIG_URL = (
    "https://raw.githubusercontent.com/KmoM88/ros_buildfarm_config/"
    "testfarm/lyrical-option1a-pipeline-orchestrator/index.yaml"
)
CLEAN_SLICE_JOB_NAME = "Lrel_poc_clean-slice-packages"
ALLOWED_TESTFARM_JOB_PREFIXES: tuple[str, ...] = (
    *("Lsrc_poc_fs_", "Lbin_poc_fs_", "Lrel_poc_fs_"),
    *("Lsrc_poc_pipe_", "Lbin_poc_pipe_", "Lrel_poc_pipe_", "Lrel_poc_clean"),
)
ALLOWED_TESTFARM_VIEW_PREFIXES: tuple[str, ...] = ("Lsrc_poc_", "Lbin_poc_", "Lrel_poc_")
POC_FS_VIEWS: tuple[str, ...] = ("Lsrc_poc_fs_uR", "Lbin_poc_fs_uR64", "Lrel_poc_fs")
POC_PIPE_VIEWS: tuple[str, ...] = ("Lsrc_poc_pipe_uR", "Lbin_poc_pipe_uR64", "Lrel_poc_pipe")
EXPECTED_TESTFARM_VIEWS: tuple[str, ...] = (*POC_FS_VIEWS, *POC_PIPE_VIEWS)
POC_REPO_MUTATION_JOBS: tuple[str, ...] = (
    *("Lrel_poc_fs_import-package", "Lrel_poc_pipe_import-package"),
    "Lrel_poc_fs_sync-packages-to-testing_resolute_amd64",
    "Lrel_poc_pipe_sync-packages-to-testing_resolute_amd64",
)
REQUIRED_RUNTIME_PIPELINE_PLUGINS: tuple[str, ...] = (
    *("workflow-job", "workflow-cps", "pipeline-groovy-lib", "durable-task", "publish-over-ssh"),
    *("workflow-durable-task-step", "workflow-basic-steps", "pipeline-build-step"),
    "pipeline-stage-step",
)
OPTIONAL_UI_PIPELINE_PLUGINS: tuple[str, ...] = ("pipeline-stage-view",)


def format_view_url(base_url: str, view_name: str) -> str:
    if not isinstance(view_name, str) or not (clean := view_name.strip()):
        raise ValueError("view_name must be non-empty")
    return f"{base_url.rstrip('/')}/view/{quote(clean, safe='')}/"


def format_job_url(base_url: str, job_name: str) -> str:
    if not isinstance(job_name, str) or not (clean := job_name.strip()):
        raise ValueError("job_name must be non-empty")
    return f"{base_url.rstrip('/')}/job/{quote(clean, safe='')}/"


def format_build_url(base_url: str, job_name: str, build_number: int) -> str:
    if build_number < 1:
        raise ValueError(f"build_number must be >= 1, got {build_number}")
    return f"{format_job_url(base_url, job_name)}{build_number}/"


def expected_poc_view_names(topology: TopologySelection) -> tuple[str, ...]:
    mode = TopologySelection(topology)
    if mode is TopologySelection.POC_FS:
        return POC_FS_VIEWS
    return POC_PIPE_VIEWS if mode is TopologySelection.POC_PIPE else EXPECTED_TESTFARM_VIEWS


def expected_poc_job_names(
    topology: TopologySelection, *, include_clean_job: bool = True
) -> tuple[str, ...]:
    m, jobs, ts, pkgs = TopologySelection(topology), [], TopologySelection, TIER_1A_PACKAGES
    for b, trig in (("poc_fs", "trigger-jobs"), ("poc_pipe", "pipeline-trigger-wave")):
        if m in (ts(b), ts.BOTH):
            jobs += [f"Lsrc_{b}_uR__{p}__ubuntu_resolute__source" for p in pkgs]
            jobs += [f"Lbin_{b}_uR64__{p}__ubuntu_resolute_amd64__binary" for p in pkgs]
            sync_j = f"Lrel_{b}_sync-packages-to-testing_resolute_amd64"
            jobs += [f"Lrel_{b}_import-package", sync_j, f"Lrel_{b}_{trig}"]
    return (*jobs, CLEAN_SLICE_JOB_NAME) if include_clean_job else tuple(jobs)


def is_allowed_poc_job(job_name: str) -> bool:
    ok = isinstance(job_name, str) and job_name == job_name.strip()
    return ok and job_name.startswith(ALLOWED_TESTFARM_JOB_PREFIXES)


def is_allowed_poc_view(view_name: str) -> bool:
    ok = isinstance(view_name, str) and view_name == view_name.strip()
    return ok and view_name.startswith(ALLOWED_TESTFARM_VIEW_PREFIXES)
