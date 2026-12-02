"""Hermetic unit tests for testfarm_stage models, Option 1A naming policy, and view manager."""

import json
import socket
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote, urlparse

import pytest

from buildfarm_tools.adapters.jenkins_adapter import GuardedJenkinsRequester, JenkinsApiAdapter
from buildfarm_tools.core.errors import JenkinsOperationError, SafetyViolationError
from testfarm_stage import core as tc
from testfarm_stage.adapters import FakeViewManager, JenkinsApiViewManager, ViewManagerPort


def test_models_naming_safety_and_zero_poll_view_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "socket", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError()))
    sel, ej, ev = tc.TopologySelection, tc.expected_poc_job_names, tc.expected_poc_view_names
    modes, v_all = (sel.POC_FS, sel.POC_PIPE, sel.BOTH), tc.EXPECTED_TESTFARM_VIEWS
    counts = [len(ej(m, include_clean_job=b)) for m in modes for b in (False, True)]
    both_all = ej(sel.BOTH)
    assert counts == [29, 30, 29, 30, 58, 59] and len(set(both_all)) == 59
    assert [len(ev(m)) for m in modes] == [3, 3, 6] and ev(sel.BOTH) == v_all
    assert tc.POC_FS_VIEWS == ("Lsrc_poc_fs_uR", "Lbin_poc_fs_uR64", "Lrel_poc_fs")
    assert tc.POC_PIPE_VIEWS == ("Lsrc_poc_pipe_uR", "Lbin_poc_pipe_uR64", "Lrel_poc_pipe")
    assert all(map(tc.is_allowed_poc_job, both_all)) and all(map(tc.is_allowed_poc_view, v_all))
    assert len(tc.REQUIRED_RUNTIME_PIPELINE_PLUGINS) == 9 and len(tc.POC_REPO_MUTATION_JOBS) == 4
    base, trig, v0 = "https://build.test.ros2.org/", "Lrel_poc_fs_trigger-jobs", "Lsrc_poc_fs_uR"
    assert tc.format_view_url(base, v0) == f"{base}view/{v0}/"
    assert tc.format_job_url(base, "a/b c") == f"{base}job/a%2Fb%20c/"
    assert tc.format_build_url(base, trig, 7) == f"{base}job/{trig}/7/"
    with pytest.raises(ValueError, match="build_number"):
        tc.format_build_url(base, trig, 0)
    wave = tc.StageWaveSummary("s1", "poc_pipe", 13, 13, 26, 0, 120.0)
    assert (wave.mean_import_job_seconds, wave.mean_post_cleanup_publish_seconds) == (0.0, 0.0)
    assert not tc.RebootSurvivalResult("p", "w3", ("j",), 1, 1, 13, 8.0, True, 4.0).sync_succeeded
    views, reqs = {"All": "<hudson.model.AllView/>", "Manage": "<listView/>"}, []

    def _resp(t: str = "ok", c: int = 200) -> SimpleNamespace:
        rfs = lambda: (_ for _ in ()).throw(OSError(f"HTTP {c}")) if c >= 400 else None
        d = {"status_code": c, "text": t, "content": t.encode(), "headers": {}}
        return SimpleNamespace(**d, raise_for_status=rfs)

    def _tx(method: str, url: str, *_a: Any, **kw: Any) -> SimpleNamespace:
        p, prm, raw = urlparse(url).path, kw.get("params"), kw.get("data", "")
        reqs.append((method, p, prm))
        xml = raw.decode() if isinstance(raw, bytes) else str(raw)
        if p == "/crumbIssuer/api/python":
            return _resp('{"crumbRequestField": "Jenkins-Crumb", "crumb": "c1"}')
        if p == "/api/python" and prm == {"tree": "views[name]"}:
            return _resp(json.dumps({"views": [{"name": v} for v in views]}))
        if p == "/createView":
            views[prm["name"]] = xml
            return _resp(xml)
        if p.startswith("/view/"):
            v = unquote(p.split("/")[2])
            if p.endswith("/doDelete"):
                views.pop(v, None)
                return _resp()
            views.update({v: xml} if method == "POST" else {})
            return _resp(views[v]) if v in views else _resp("", 404)
        raise AssertionError(f"Unexpected HTTP call: {method} {p} {prm}")

    prod, tf = "https://build.ros2.org", tc.CANONICAL_TESTFARM_JENKINS_URL
    ro_req = GuardedJenkinsRequester(prod, transport=_tx)
    ro_vm = JenkinsApiViewManager(JenkinsApiAdapter(prod, requester=ro_req))
    assert ro_vm.list_view_names() == ["All", "Manage"]
    kw: dict[str, Any] = {"username": "u", "password": "p", "allow_mutation": True}
    rw_req = GuardedJenkinsRequester(tf, **kw, transport=_tx)
    pfxs = tc.ALLOWED_TESTFARM_JOB_PREFIXES
    adapter = JenkinsApiAdapter(tf, **kw, allowed_mutation_prefixes=pfxs, requester=rw_req)
    vm, fake_vm = JenkinsApiViewManager(adapter), FakeViewManager()
    assert isinstance(vm, ViewManagerPort) and isinstance(fake_vm, ViewManagerPort)
    bad_jobs = (
        *("Rsrc_uR__ament_package__ubuntu_resolute__source", "Hbin_uJ64__rclcpp"),
        *("Lbin_uR64__rcutils__ubuntu_resolute_amd64__binary", "import_upstream"),
    )
    bad_vs, mgrs = ("Manage", "all", "Rbin_uR64"), (vm, fake_vm)
    assert not any(map(tc.is_allowed_poc_job, bad_jobs))
    assert not any(map(tc.is_allowed_poc_view, bad_vs))
    b0 = (lambda: JenkinsApiAdapter(prod, allow_mutation=True), lambda: ro_vm.delete_view("Manage"))
    b1 = (lambda: FakeViewManager(base_url=prod), lambda: ro_vm.create_or_update_view(v0, "<v/>"))
    b2 = [lambda j=j: adapter.create_or_update_job(j, "<project/>") for j in bad_jobs]
    b3 = [lambda m=m, v=v: m.create_or_update_view(v, "<v/>") for m in mgrs for v in bad_vs]
    b4 = [lambda m=m, v=v: m.delete_view(v) for m in mgrs for v in bad_vs]
    for fn in (*b0, *b1, *b2, *b3, *b4):
        with pytest.raises(SafetyViolationError):
            fn()
    reqs.clear()
    for mgr in mgrs:
        (mgr.create_or_update_view(v0, "<v>1</v>"), mgr.create_or_update_view(v0, "<v>2</v>"))
        assert v0 in mgr.list_view_names() and mgr.delete_view(v0) is None
        assert v0 not in mgr.list_view_names()
        with pytest.raises(JenkinsOperationError, match="Unknown Jenkins view"):
            mgr.delete_view(v0)
    assert all(not (p == "/api/python" and prm != {"tree": "views[name]"}) for _, p, prm in reqs)
