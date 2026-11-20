"""Hermetic unit tests for DeadlineContext, models, errors, and SafetyPolicy."""

from dataclasses import dataclass, field

import pytest

from buildfarm_tools import core


@dataclass
class FakeClock:
    now: float = 100.0
    slept: list[float] = field(default_factory=list)

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def test_deadline_context_and_core_contracts() -> None:
    clock = FakeClock(now=50.0)
    ctx = core.DeadlineContext.from_timeout(10.0, clock=clock)
    assert ctx.remaining_seconds() == pytest.approx(10.0) and ctx.remaining_int_seconds() == 10
    ctx.sleep(4.0)
    assert ctx.remaining_seconds() == pytest.approx(6.0)
    ctx.sleep(20.0)
    assert clock.slept == [4.0, 6.0]
    for fn in (ctx.check, lambda: ctx.sleep(1.0)):
        with pytest.raises(core.DeadlineExceededError):
            fn()
    assert (len(core.TIER_1A_PACKAGES), core.TIER_1A_PACKAGES[-1]) == (13, "rclcpp")
    assert (core.TIER_1A_PACKAGES[0], core.DockerMode.BASELINE) == ("ament_package", "baseline")
    assert issubclass(core.JenkinsEndpointBlockedError, core.JenkinsOperationError)
    err = core.CommandExecutionError(["docker", "exec", "rosbf-repo"], 1, "boom")
    assert err.cmd == ("docker", "exec", "rosbf-repo") and err.returncode == 1


def test_safety_policy_guards() -> None:
    core.SafetyPolicy.validate_jenkins_url("http://jenkins:8080", allow_mutation=True)
    core.SafetyPolicy.validate_jenkins_url("https://build.ros2.org", allow_mutation=False)
    urls = ("https://build.ros2.org", "https://build.test.ros2.org", "https://jenkins.evil.com", "")
    for u in urls:
        with pytest.raises(core.SafetyViolationError):
            core.SafetyPolicy.validate_jenkins_url(u, allow_mutation=True)
    base = "/var/repos/ubuntu/building"
    core.SafetyPolicy.validate_reprepro_operation(base)
    core.SafetyPolicy.validate_reprepro_operation("checkpool")
    for p in (f"{base}/pool/main/a.deb", f"{base}/pool", f"{base}/dists/resolute", f"{base}/dists"):
        with pytest.raises(core.SafetyViolationError):
            core.SafetyPolicy.validate_reprepro_operation(p)
    d = {"lyrical": {"notification_emails": []}}
    idx = {"jenkins_url": "http://jenkins:8080", "notification_emails": [], "distributions": d}
    notif = {"emails": [], "maintainers": False}
    rel = {"target_repository": "http://repo/ubuntu/building", "notifications": notif}
    core.SafetyPolicy.validate_buildfarm_configs(idx, rel)
    for m_idx, m_rel in (
        ({"jenkins_url": "https://build.ros2.org"}, {}),
        ({"notification_emails": ["ops@ros.org"]}, {}),
        ({"distributions": {"lyrical": {"notification_emails": ["ops@ros.org"]}}}, {}),
        ({}, {"notifications": {"emails": [], "maintainers": True}}),
        ({}, {"notifications": {"emails": ["ops@ros.org"], "maintainers": False}}),
        ({}, {"target_repository": "http://repo.ros2.org/ubuntu/building"}),
    ):
        with pytest.raises(core.SafetyViolationError):
            core.SafetyPolicy.validate_buildfarm_configs({**idx, **m_idx}, {**rel, **m_rel})
