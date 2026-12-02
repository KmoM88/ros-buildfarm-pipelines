"""Hermetic tests for testfarm_stage preflight, deploy, and drain-gated cleanup flows."""

from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import yaml
from fakes import FakeArtifactStore, FakeClock, FakeJenkinsAdapter

from buildfarm_tools import adapters as ba
from buildfarm_tools import core as bc
from testfarm_stage import adapters as ta
from testfarm_stage import core as tc
from testfarm_stage import orchestration as to

REF_JOB = "Rsrc_uR__ament_package__ubuntu_resolute__source"
BASE_PLUGINS = {p: "1.0" for p in tc.REQUIRED_RUNTIME_PIPELINE_PLUGINS[:5]}
PGP_KEY = "-----BEGIN PGP PUBLIC KEY BLOCK-----\nVersion: G1\n\nKEY99==\n-----END PGP PUBLIC KEY BLOCK-----\n"


def _inv(plugins: dict[str, str]) -> ba.ControllerInventory:
    execs = {"buildagent": 4, "building_repository": 1}
    return ba.ControllerInventory("2.580.2", False, ("All", "Manage"), plugins, execs, 5, 3, 3)


def test_preflight_plugins_pgp_and_deploy_flows(tmp_path: Path) -> None:
    ctx, store = bc.DeadlineContext.from_timeout(60.0, FakeClock()), FakeArtifactStore()
    idx, doc = tmp_path / "index.yaml", {"prerequisites": {"debian_repository_keys": [PGP_KEY]}}
    idx.write_text(yaml.safe_dump(doc), "utf-8")
    jk = FakeJenkinsAdapter(configs={REF_JOB: "<p>KEY99==</p>"}, inventory=_inv(BASE_PLUGINS))
    kw = {"check_write_crumb": True, "config_index_path": idx, "artifact_store": store}
    rep0 = to.run_preflight(ctx, jk, **kw)  # type: ignore[arg-type]
    assert rep0.poc_fs_ready and not rep0.poc_pipe_ready and rep0.pgp_key_verified is True
    assert rep0.write_crumb_ok is True and store.read_json("preflight.json")["poc_fs_ready"]  # type: ignore[index]
    assert "https://build.test.ros2.org/view/Lrel_poc_pipe/" in to.format_readiness_report(rep0)
    jk.configs[REF_JOB] = "<p>WRONGKEY==</p>"
    assert to.run_preflight(ctx, jk, config_index_path=idx).pgp_key_verified is False
    jk.configs[REF_JOB] = "<p>KEY99==</p>"
    jk.inventory = _inv({p: "1.0" for p in tc.REQUIRED_RUNTIME_PIPELINE_PLUGINS})
    rep1 = to.run_preflight(ctx, jk, config_index_path=idx)
    assert rep1.optional_plugins["pipeline-stage-view"] is None and rep1.poc_pipe_ready
    vm, rdr, out = ta.FakeViewManager(), ta.FakeStageXmlRenderer(), []
    jk.events.clear()
    d_kw = {"dry_run": True, "artifact_store": store, "output_fn": out.append}
    dry = to.deploy_topology(ctx, jk, vm, rdr, **d_kw)  # type: ignore[arg-type]
    assert (len(dry.views), len(dry.jobs), len(vm.views), len(jk.configs)) == (6, 59, 0, 1)
    assert "rendered_xml/jobs/Lrel_poc_clean-slice-packages.xml" in store.files
    with pytest.raises(bc.JenkinsOperationError, match="missing plugins"):
        to.deploy_topology(ctx, jk, vm, rdr, topology=tc.TopologySelection.POC_PIPE, readiness=rep0)
    out.clear()
    to.deploy_topology(ctx, jk, vm, rdr, readiness=rep1, output_fn=out.append)
    assert (len(vm.views), len(jk.configs)) == (6, 60) and "jenkins.list_job_names" not in jk.events
    urls = ("view/Lrel_poc_pipe/", "job/Lrel_poc_pipe_pipeline-trigger-wave/")
    assert all(f"https://build.test.ros2.org/{u}" in "\n".join(out) for u in urls)
    jk.requester = Mock(_get_crumb_data=Mock(side_effect=RuntimeError("403")))  # type: ignore[attr-defined]
    rep_c = to.run_preflight(ctx, jk, check_write_crumb=True)
    assert rep_c.write_crumb_ok is False and not rep_c.poc_fs_ready


def test_clean_slice_apt_repo_drain_and_teardown_safety() -> None:
    events, lines, ticks, status = [], [], 0, "SUCCESS"
    imp, clean = "Lrel_poc_fs_import-package", tc.CLEAN_SLICE_JOB_NAME

    def _on_sleep(_s: float) -> None:
        nonlocal ticks
        ticks += 1
        if ticks == 2:
            jk.set_job_state(imp, running=False)
        if clean in jk.jobs and jk.jobs[clean].queued:
            n = (jk.jobs[clean].last_build_number or 0) + 1
            jk.add_build(bc.BuildRecord(clean, n, status, 3.0))
            jk.set_job_state(clean, queued=False, running=False, last_build_number=n)

    ctx = bc.DeadlineContext.from_timeout(120.0, FakeClock(on_sleep=_on_sleep, event_log=events))
    jk = FakeJenkinsAdapter(jobs=[REF_JOB, imp, clean], event_log=events)
    (jk.set_job_state(imp, running=True), jk.add_build(bc.BuildRecord(clean, 3, "SUCCESS", 2.0)))
    rec = to.clean_slice_apt(ctx, jk, poll_seconds=5.0, output_fn=lines.append)
    assert rec.build_number == 4 and f"{clean}/4/" in "\n".join(lines)
    assert "jenkins.list_job_names" not in events
    assert events[: events.index(f"jenkins.invoke_job:{clean}")].count("clock.sleep:5") == 2
    e503 = bc.JenkinsEndpointBlockedError("503")
    with patch.object(jk, "get_job_state", side_effect=e503), pytest.raises(type(e503)):
        to.wait_for_poc_repo_jobs_idle(ctx, jk)
    status = "FAILURE"
    with pytest.raises(bc.JenkinsOperationError, match="FAILURE"):
        to.clean_slice_apt(ctx, jk, poll_seconds=5.0, output_fn=lines.append)
    vm = ta.FakeViewManager(views={"Manage": "<v/>"})
    to.deploy_topology(ctx, jk, vm, ta.FakeStageXmlRenderer(), output_fn=lambda _m: None)
    with pytest.raises(bc.SafetyViolationError, match="confirm=True"):
        to.teardown_poc_resources(ctx, jk, vm, confirm=False)
    fs = tc.TopologySelection.POC_FS
    fs_j, fs_v = to.teardown_poc_resources(ctx, jk, vm, topology=fs, confirm=True)
    assert (len(fs_j), len(fs_v)) == (29, 3) and clean in jk.jobs
    all_j, all_v = to.teardown_poc_resources(ctx, jk, vm, confirm=True, output_fn=lines.append)
    assert (len(all_j), len(all_v), set(jk.jobs), set(vm.views)) == (30, 3, {REF_JOB}, {"Manage"})
