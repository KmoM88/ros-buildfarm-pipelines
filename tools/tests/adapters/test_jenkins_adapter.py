"""Hermetic unit tests for GuardedJenkinsRequester triple read-only protection layers."""

import socket
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import pytest

from buildfarm_tools.adapters.jenkins_adapter import GuardedJenkinsRequester
from buildfarm_tools.core.errors import JenkinsEndpointBlockedError, SafetyViolationError


@dataclass
class _FakeResponse:
    status_code: int = 200
    text: str = "ok"
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def content(self) -> bytes:
        return self.text.encode("utf-8")


def test_guarded_requester_triple_readonly_layers_503_and_local_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _forbid_socket(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Network sockets are forbidden in hermetic unit tests")

    monkeypatch.setattr(socket, "socket", _forbid_socket)

    for forbidden in ("https://build.ros2.org", "https://ci.ros2.org"):
        with pytest.raises(SafetyViolationError):
            GuardedJenkinsRequester(forbidden, allow_mutation=True)
    with pytest.raises(ValueError, match="username and password"):
        GuardedJenkinsRequester("https://build.ros2.org", username="only-user")

    calls: list[tuple[str, str]] = []
    base = "https://build.ros2.org"

    def _ro_transport(method: str, url: str, *_args: Any, **_kwargs: Any) -> _FakeResponse:
        calls.append((method, url))
        if url.endswith("/blocked/api/python"):
            return _FakeResponse(status_code=503, text="Service Unavailable", url=url)
        return _FakeResponse(status_code=200, text="ok", url=url)

    ro = GuardedJenkinsRequester(
        base,
        username="kmom88",
        password="synthetic-write-capable-token",
        allow_mutation=False,
        transport=_ro_transport,
    )
    assert ro._get_crumb_data() is False

    # Layer 1: CrumbRequester POST methods
    for post_call in (
        lambda: ro.post_url(f"{base}/api/python"),
        lambda: ro.post_and_confirm_status(f"{base}/quietDown", data=""),
        lambda: ro.post_xml_and_confirm_status(f"{base}/createItem", data="<project/>"),
        lambda: ro.post_xml_and_confirm_status(f"{base}/createView", data="<listView/>"),
    ):
        with pytest.raises(SafetyViolationError):
            post_call()

    # Layer 2: session.request non-GET/HEAD methods
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        with pytest.raises(SafetyViolationError):
            ro.session.request(method, f"{base}/api/python")

    # Layer 3: mutating Jenkins path segments on GET/HEAD and session.request
    blocked_paths = (
        "/job/foo/build",
        "/job/foo/buildWithParameters",
        "/quietDown",
        "/cancelQuietDown",
        "/createView",
        "/createView?name=Lsrc_poc_fs_uR",
        "/job/foo/1/doDelete",
        "/scriptText",
        "/safeRestart",
        "/job/foo/1/stop",
        "/queue/cancelItem?id=7",
        "/job/foo/%62uild",
    )
    for path in blocked_paths:
        url = f"{base}{path}"
        with pytest.raises(SafetyViolationError):
            ro.get_url(url)
        with pytest.raises(SafetyViolationError):
            ro.get_and_confirm_status(url)
        with pytest.raises(SafetyViolationError):
            ro.session.request("GET", url)

    assert calls == []
    for allowed_path in ("/job/Lbin_uR64__rcutils/12/consoleText", "/api/python"):
        assert ro.get_and_confirm_status(f"{base}{allowed_path}").text == "ok"
    assert len(calls) == 2

    with pytest.raises(JenkinsEndpointBlockedError):
        ro.get_url(f"{base}/job/blocked/api/python")

    # Local lab (http://jenkins:8080) with allow_mutation=True permits crumb-authenticated POST
    local_calls: list[tuple[str, str]] = []

    def _local_transport(method: str, url: str, *_args: Any, **_kwargs: Any) -> _FakeResponse:
        local_calls.append((method, urlparse(url).path))
        if url.endswith("/crumbIssuer/api/python"):
            return _FakeResponse(200, "{'crumbRequestField': 'Jenkins-Crumb', 'crumb': 'c1'}", url)
        return _FakeResponse(200, "mutated", url)

    local = GuardedJenkinsRequester(
        "http://jenkins:8080", allow_mutation=True, transport=_local_transport
    )
    assert local.post_and_confirm_status("http://jenkins:8080/quietDown", data="").text == "mutated"
    assert local_calls == [("GET", "/crumbIssuer/api/python"), ("POST", "/quietDown")]
