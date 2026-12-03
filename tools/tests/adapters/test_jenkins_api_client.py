"""Hermetic unit tests for JenkinsApiAdapter read-only queries, wfapi stages, and lab mutations."""

import json
import socket
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

import pytest

from buildfarm_tools import adapters as adp
from buildfarm_tools.core import errors as err
from buildfarm_tools.core.models import SectionTiming
from buildfarm_tools.orchestration.testfarm_flow import REQUIRED_PIPELINE_PLUGINS


def _resp(s: str = "ok", code: int = 200, **h: str) -> SimpleNamespace:
    js = lambda: json.loads(s)
    rfs = lambda: (_ for _ in ()).throw(OSError(f"HTTP {code}")) if code >= 400 else None
    return SimpleNamespace(
        status_code=code, text=s, content=s.encode(), headers=h, json=js, raise_for_status=rfs
    )


def _jr(**kw: Any) -> SimpleNamespace:
    return _resp(json.dumps(kw))


def _make_env(base: str, *, allow_mutation: bool = False) -> tuple[adp.JenkinsApiAdapter, Any]:
    configs, builds, events = {"fs": "<project/>", "wf": "<flow-definition/>"}, {3}, []
    params_log: list[tuple[str, Any]] = []
    quieting, jurl = False, f"{base}/job"
    fs_log = "00:00:01 # BEGIN SECTION: build\n00:00:02 Package 'p' version: 1.2-1\n00:00:04 # END SECTION\n"
    wf_log = "Running on agent\nResuming build after Jenkins restart\n"
    wf_cls = "org.jenkinsci.plugins.workflow.job.WorkflowRun"
    q_item, lb4 = {"id": 11, "task": {"name": "wf"}, "why": "w", "buildable": True}, {"number": 4}
    static = {
        "/crumbIssuer/api/python": _jr(crumbRequestField="Jenkins-Crumb", crumb="c1"),
        "/queue/api/python": _jr(items=[q_item]),
        "/job/blocked/api/python": _resp("blocked", 503),
        "/job/missing/api/python": _resp("missing", 404),
        "/job/wf/api/python": _jr(color="blue_anime", buildable=True, inQueue=True, lastBuild=lb4),
        "/job/fs/9/api/python": _jr(result="SUCCESS", duration=3500, timestamp=1700000000000),
        "/job/fs/9/consoleText": _resp(fs_log),
        "/job/fs/404/consoleText": _resp("", 404),
        "/job/wf/4/api/python": _jr(_class=wf_cls, result="SUCCESS", duration=5000),
        "/job/wf/4/consoleText": _resp(wf_log),
        "/job/wf/4/timestamps": _resp("", 404),
        "/job/wf/4/wfapi/describe": _jr(stages=[{"name": "Compile", "durationMillis": 4200}]),
        "/job/fs/buildWithParameters": _resp("q", 201, location=f"{base}/queue/item/42/"),
        "/queue/item/42/api/python": _jr(id=42),
    }

    def _tx(method: str, url: str, *_a: Any, **kw: Any) -> SimpleNamespace:
        nonlocal quieting
        path = "/" + "/".join(s for s in urlparse(url).path.split("/") if s)
        raw = kw.get("data", "")
        events.append((method, path))
        params_log.append((path, kw.get("params")))
        xml = raw.decode() if isinstance(raw, bytes) else str(raw)
        if path in static:
            return static[path]
        if path == "/api/python":
            jobs = [{"name": n, "url": f"{jurl}/{n}/", "color": "blue"} for n in configs]
            return _jr(jobs=jobs, quietingDown=quieting)
        if path in ("/job/fs/api/python", "/job/pkg/api/python"):
            n, acts = path.split("/")[2], [{"parameterDefinitions": [{}]}]
            b = [{"number": i, "url": f"{jurl}/{n}/{i}/"} for i in sorted({8, 9} | builds)]
            return _jr(url=f"{jurl}/{n}/", disabled=False, actions=acts, builds=b, lastBuild=b[-1])
        if path in ("/quietDown", "/cancelQuietDown", "/restart"):
            if path != "/restart":
                quieting = path == "/quietDown"
            return _resp()
        if path == "/createItem":
            configs[kw["params"]["name"]] = xml
            return _resp()
        if path.startswith("/job/") and path.endswith("/config.xml"):
            name = path.split("/")[2]
            if method == "POST":
                configs[name] = xml
                return _resp(xml)
            return _resp(configs[name]) if name in configs else _resp("", 404)
        if path in ("/job/fs/3/doDelete", "/job/pkg/doDelete"):
            builds.discard(3) if "/3/" in path else configs.pop("pkg")
            return _resp()
        raise AssertionError(f"Unhandled {method} {path}")

    auth: dict[str, Any] = {"username": "u", "password": "secret", "allow_mutation": allow_mutation}
    red, req = adp.RedactingFilter(), adp.GuardedJenkinsRequester(base, **auth, transport=_tx)
    env = adp.JenkinsApiAdapter(base, **auth, requester=req, redactor=red)
    return env, (configs, builds, events, red, req, params_log)


def test_jenkins_api_adapter_readonly_and_lab_mutations(monkeypatch: pytest.MonkeyPatch) -> None:
    assert {"workflow-basic-steps", "pipeline-stage-step"} <= set(REQUIRED_PIPELINE_PLUGINS)
    monkeypatch.setattr(socket, "socket", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError()))
    with pytest.raises(err.SafetyViolationError):
        adp.JenkinsApiAdapter("https://build.ros2.org", allow_mutation=True)
    with pytest.raises(ValueError, match="username and password"):
        adp.JenkinsApiAdapter("https://build.ros2.org", username="only-user")

    ro, (_, _, _, red, _, ro_params) = _make_env("https://build.ros2.org")
    assert red.scrub("tok=secret") == "tok=[REDACTED]"
    assert (ro.list_job_names(), ro.is_quieting_down()) == (["fs", "wf"], False)
    assert ro.get_job_state("fs") == adp.JobState("fs", True, False, False, 9)
    assert ro.get_job_state("wf") == adp.JobState("wf", True, True, True, 4)
    assert ro.get_job_config("fs") == "<project/>"
    with pytest.raises(err.JenkinsOperationError, match="Unknown Jenkins job"):
        ro.get_job_config("missing")
    assert "Package 'p' version: 1.2-1" in ro.get_build_console("fs", 9)
    with pytest.raises(ValueError, match="build_number"):
        ro.get_build_console("fs", 0)
    with pytest.raises(err.JenkinsOperationError, match="Unknown build"):
        ro.get_build_console("fs", 404)
    assert ro.get_recent_build_numbers("fs", limit=2) == [9, 8]
    rec = ro.get_build_record("fs", 9)
    assert (rec.package_version, rec.sections) == ("1.2-1", (SectionTiming("build", 3.0),))
    assert rec.resumed_after_restart is False
    wf_rec = ro.get_build_record("wf", 4)
    assert wf_rec.sections == (SectionTiming("Compile", 4.2),) and wf_rec.resumed_after_restart
    assert ro.get_queue_items() == [adp.QueueItemInfo(11, "wf", "w", False, True, False)]
    assert (
        "/queue/api/python",
        {"tree": "items[id,why,blocked,buildable,stuck,task[name]]"},
    ) in ro_params
    with pytest.raises(err.JenkinsEndpointBlockedError):
        ro.get_job_state("blocked")
    ro_ops = (
        ro.quiet_down,
        ro.cancel_quiet_down,
        ro.restart_controller,
        lambda: ro.invoke_job("fs"),
    )
    ro_ops2 = (lambda: ro.delete_build("fs", 3), lambda: ro.delete_job("fs"))
    for op in (*ro_ops, *ro_ops2, lambda: ro.create_or_update_job("fs", "<project/>")):
        with pytest.raises(err.SafetyViolationError):
            op()

    lurl = "http://jenkins:8080"
    lab, (configs, builds, events, _, rw_req, _) = _make_env(lurl, allow_mutation=True)
    with pytest.raises(err.SafetyViolationError):
        adp.JenkinsApiAdapter(lurl, requester=rw_req)
    assert (lab.quiet_down(), lab.is_quieting_down()) == (None, True)
    assert (lab.cancel_quiet_down(), lab.is_quieting_down()) == (None, False)
    lab.restart_controller()
    assert ("POST", "/restart") in events
    tf_no_admin, _ = _make_env("https://build.test.ros2.org", allow_mutation=True)
    with pytest.raises(err.SafetyViolationError, match="explicit admin opt-in"):
        tf_no_admin.restart_controller()
    events.clear()
    lab.create_or_update_job("pkg", "<project><description>v1</description></project>")
    lab.create_or_update_job("pkg", "<project><description>v2</description></project>")
    assert ("POST", "/job/pkg/doDelete") not in events
    lab.create_or_update_job("pkg", "<flow-definition><script/></flow-definition>")
    assert ("POST", "/job/pkg/doDelete") in events
    assert configs["pkg"] == "<flow-definition><script/></flow-definition>"
    assert lab.invoke_job("fs", {"ref": "main"}) == 42
    with pytest.raises(err.JenkinsOperationError):
        lab.invoke_job("missing")
    with pytest.raises(ValueError, match="build_number"):
        lab.delete_build("fs", 0)
    lab.delete_build("fs", 3)
    lab.delete_job("pkg")
    assert 3 not in builds and "pkg" not in configs
    with pytest.raises(err.JenkinsOperationError, match="Unknown Jenkins job"):
        lab.delete_job("pkg")
    assert ("GET", "/api/python") not in events
