"""Hermetic unit tests for flock-serialized ContainerRepreproAdapter and pool/dists safety."""

import subprocess
from collections.abc import Sequence

import pytest

from buildfarm_tools.adapters.docker_adapter import ContainerDockerAdapter
from buildfarm_tools.adapters.reprepro_adapter import ContainerRepreproAdapter, RepreproPort
from buildfarm_tools.core.deadline import Clock, DeadlineContext
from buildfarm_tools.core.errors import (
    CommandExecutionError,
    SafetyViolationError,
    StorageIntegrityError,
)


class _StaticClock(Clock):
    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _ok(cmd: Sequence[str], stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(list(cmd), 0, stdout=stdout, stderr=stderr)


def test_reprepro_adapter_flock_wrapping_jenkins_agent_and_safety_violations() -> None:
    recorded: list[list[str]] = []

    def runner(cmd: Sequence[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        recorded.append(list(cmd))
        if cmd[-2:] == ["list", "resolute"]:
            out = (
                "resolute|main|amd64: ros-lyrical-rclcpp 29.0.0-1resolute\n"
                "resolute|main|source: ros-lyrical-rclcpp 29.0.0-1resolute\n"
                "resolute|main|amd64: ros-lyrical-rcutils 7.0.0-1resolute\n"
            )
            return _ok(cmd, stdout=out)
        if "find" in cmd:
            return _ok(cmd, stdout="/var/repos/ubuntu/building/queue/resolute/Lbin_rclcpp__1\n")
        return _ok(cmd)

    ctx = DeadlineContext.from_timeout(30.9, clock=_StaticClock())
    reprepro = ContainerRepreproAdapter(ContainerDockerAdapter(runner=runner))
    assert isinstance(reprepro, RepreproPort)

    reprepro.remove_source(ctx, "building", "ros-lyrical-rclcpp")
    reprepro.remove_matched(ctx, "ros-lyrical-*")
    reprepro.delete_unreferenced_and_clear_vanished(ctx)
    reprepro.verify_integrity(ctx)
    pkgs = reprepro.list_packages(ctx, "building")
    arch_pkgs = reprepro.list_packages(ctx, "building", architecture="amd64")
    pruned = reprepro.prune_incoming_queue(ctx, max_age_minutes=60)

    assert pkgs == ["ros-lyrical-rclcpp", "ros-lyrical-rcutils"]
    assert arch_pkgs == ["ros-lyrical-rclcpp", "ros-lyrical-rcutils"]
    assert pruned == ["/var/repos/ubuntu/building/queue/resolute/Lbin_rclcpp__1"]

    prefix = ["docker", "exec", "-u", "jenkins-agent", "rosbf-repo", "flock", "--timeout", "30"]
    assert all(c[:8] == prefix for c in recorded)

    reprepro_cmds = [c for c in recorded if "reprepro" in c]
    assert len(reprepro_cmds) == 1 + 3 + 6 + 6 + 2
    assert {c[8] for c in reprepro_cmds} == {
        "/var/repos/ubuntu/building/lock",
        "/var/repos/ubuntu/testing/lock",
        "/var/repos/ubuntu/main/lock",
    }

    for bad in ("pool/main/r/rclcpp.deb", "/var/repos/ubuntu/building/dists/resolute", "../etc"):
        with pytest.raises(SafetyViolationError):
            reprepro.remove_source(ctx, "building", bad)
        with pytest.raises(SafetyViolationError):
            reprepro.remove_source(ctx, bad, "ros-lyrical-rclcpp")
        with pytest.raises(SafetyViolationError):
            reprepro.prune_incoming_queue(ctx, queue_dir=bad)
    with pytest.raises(SafetyViolationError):
        reprepro.prune_incoming_queue(ctx, queue_dir="/var/repos/ubuntu/building/db")


def test_reprepro_adapter_integrity_and_missing_queue_handling() -> None:
    ctx = DeadlineContext.from_timeout(15.0, clock=_StaticClock())

    def missing_queue(cmd: Sequence[str], _t: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            list(cmd), 1, stdout="", stderr="No such file or directory"
        )

    assert (
        ContainerRepreproAdapter(ContainerDockerAdapter(runner=missing_queue)).prune_incoming_queue(
            ctx
        )
        == []
    )

    def bad_pool(cmd: Sequence[str], _t: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(cmd), 1, stdout="", stderr="missing file in pool")

    bad_reprepro = ContainerRepreproAdapter(ContainerDockerAdapter(runner=bad_pool))
    with pytest.raises(StorageIntegrityError):
        bad_reprepro.verify_integrity(ctx)
    with pytest.raises(CommandExecutionError):
        bad_reprepro.remove_source(ctx, "building", "ros-lyrical-rclcpp")
