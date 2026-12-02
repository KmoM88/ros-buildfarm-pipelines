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
    assert core.BuildRecord("j", 1, "SUCCESS", 1.0).resumed_after_restart is False
    assert issubclass(core.JenkinsEndpointBlockedError, core.JenkinsOperationError)
    err = core.CommandExecutionError(["docker", "exec", "rosbf-repo"], 1, "boom")
    assert err.cmd == ("docker", "exec", "rosbf-repo") and err.returncode == 1


def test_safety_policy_guards() -> None:
    core.SafetyPolicy.validate_jenkins_url("http://jenkins:8080", allow_mutation=True)
    core.SafetyPolicy.validate_jenkins_url("https://build.test.ros2.org", allow_mutation=True)
    core.SafetyPolicy.validate_jenkins_url("https://build.ros2.org", allow_mutation=False)
    for u in ("https://build.ros2.org", "https://ci.ros2.org", "https://jenkins.evil.com", ""):
        with pytest.raises(core.SafetyViolationError):
            core.SafetyPolicy.validate_jenkins_url(u, allow_mutation=True)
    core.SafetyPolicy.validate_testfarm_job_mutation(
        "https://build.test.ros2.org", "Lbin_poc_pipe_uR64__rcutils", ("Lbin_poc_pipe_",)
    )
    for bad_job, bad_pfxs in (
        ("Lbin_uR64__rcutils__ubuntu_resolute_amd64__binary", ("Lbin_poc_pipe_",)),
        ("Lbin_poc_pipe_uR64__rcutils", ()),
        ("", ("Lbin_poc_pipe_",)),
    ):
        with pytest.raises(core.SafetyViolationError):
            core.SafetyPolicy.validate_testfarm_job_mutation(
                "https://build.test.ros2.org", bad_job, bad_pfxs
            )
    core.SafetyPolicy.validate_testfarm_view_mutation("http://jenkins:8080", "Manage")
    core.SafetyPolicy.validate_testfarm_view_mutation(
        "https://build.test.ros2.org", "Lsrc_poc_fs_uR", ("Lsrc_poc_fs_",)
    )
    for bad_view, bad_vpfxs in (
        ("Manage", ("Lsrc_poc_fs_",)),
        ("all", ("Lsrc_poc_fs_",)),
        ("Rbin_uR64", ("Lsrc_poc_fs_",)),
        ("Lsrc_poc_fs_uR", ()),
        ("", ("Lsrc_poc_fs_",)),
    ):
        with pytest.raises(core.SafetyViolationError):
            core.SafetyPolicy.validate_testfarm_view_mutation(
                "https://build.test.ros2.org", bad_view, bad_vpfxs
            )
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
