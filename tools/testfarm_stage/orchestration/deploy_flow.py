"""Option 1A topology deployment (--dry-run and live) with readiness gating and clickable URLs."""

from collections.abc import Callable

from buildfarm_tools.adapters.artifact_store import ArtifactStorePort
from buildfarm_tools.adapters.jenkins_adapter import JenkinsPort
from buildfarm_tools.core.deadline import DeadlineContext
from buildfarm_tools.core.errors import JenkinsOperationError
from testfarm_stage.adapters.view_manager import ViewManagerPort
from testfarm_stage.adapters.xml_renderer import StageXmlRendererPort
from testfarm_stage.core import naming_policy as np
from testfarm_stage.core.models import ReadinessReport, RenderedStageBundle, TopologySelection

_ENTRYPOINTS = ("Lrel_poc_fs_trigger-jobs", "Lrel_poc_pipe_pipeline-trigger-wave")


def _enforce_readiness(mode: TopologySelection, r: ReadinessReport) -> None:
    if r.poc_fs_ready if mode is TopologySelection.POC_FS else r.poc_pipe_ready:
        return
    ex = r.role_executors
    checks = (
        ("quieting_down", r.quieting_down),
        ("collisions", bool(r.non_poc_job_collisions or r.non_poc_view_collisions)),
        ("missing_executors", ex.get("buildagent", 0) < 1 or ex.get("building_repository", 0) < 1),
        ("pgp_or_crumb_failed", r.pgp_key_verified is False or r.write_crumb_ok is False),
    )
    reasons = [label for label, bad in checks if bad]
    req = ("publish-over-ssh",) if mode is TopologySelection.POC_FS else tuple(r.required_plugins)
    if missing := [p for p in req if r.required_plugins.get(p) is None]:
        reasons.append(f"missing plugins: {', '.join(missing)}")
    raise JenkinsOperationError(f"Cannot deploy {mode.value}: {'; '.join(reasons) or 'not ready'}")


def deploy_topology(
    ctx: DeadlineContext,
    jenkins: JenkinsPort,
    view_manager: ViewManagerPort,
    renderer: StageXmlRendererPort,
    *,
    topology: TopologySelection = TopologySelection.BOTH,
    dry_run: bool = False,
    jenkins_url: str = np.CANONICAL_TESTFARM_JENKINS_URL,
    readiness: ReadinessReport | None = None,
    artifact_store: ArtifactStorePort | None = None,
    output_fn: Callable[[str], None] = print,
) -> RenderedStageBundle:
    mode = TopologySelection(topology)
    ctx.check()
    bundle = renderer.render(mode)
    np.validate_rendered_bundle(bundle)
    if dry_run:
        if artifact_store is not None:
            for k, items in (("views", bundle.views), ("jobs", bundle.jobs)):
                for name, xml in items.items():
                    artifact_store.write_markdown(f"rendered_xml/{k}/{name}.xml", xml)
        output_fn(f"Dry-run validated {len(bundle.views)} views, {len(bundle.jobs)} jobs ({mode})")
        return bundle
    if readiness is not None:
        _enforce_readiness(mode, readiness)
    for v_name, v_xml in bundle.views.items():
        (ctx.check(), view_manager.create_or_update_view(v_name, v_xml))
        output_fn(f"Deployed view {v_name}: {np.format_view_url(jenkins_url, v_name)}")
    for j_name, j_xml in bundle.jobs.items():
        (ctx.check(), jenkins.create_or_update_job(j_name, j_xml))
    for ep in (*_ENTRYPOINTS, np.CLEAN_SLICE_JOB_NAME):
        if ep in bundle.jobs:
            output_fn(f"Deployed entrypoint {ep}: {np.format_job_url(jenkins_url, ep)}")
    return bundle
