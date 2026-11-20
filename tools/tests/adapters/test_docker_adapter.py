"""Hermetic unit tests for ContainerDockerAdapter argv construction, cleanup, chaos, and timeouts."""

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass

import pytest

from buildfarm_tools.adapters.docker_adapter import ContainerDockerAdapter, DockerPort
from buildfarm_tools.core.deadline import DeadlineContext
from buildfarm_tools.core.errors import CommandExecutionError, DeadlineExceededError


@dataclass
class _StaticClock:
    now: float = 100.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _ok(cmd: Sequence[str], stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(list(cmd), 0, stdout=stdout, stderr="")


def test_docker_adapter_warm_preserve_cold_reset_registry_chaos_and_deadlines() -> None:
    recorded: list[tuple[list[str], float, str | None]] = []
    images_stdout = (
        "ubuntu:resolute\nregistry:5000/ros-buildfarm/task-generator-lyrical-amd64:resolute\n"
        "registry:5000/ros-buildfarm/binarydeb-base-lyrical-amd64:resolute\n"
        "sourcedeb.lyrical_ament_package:latest\nbinarydeb_task_generation.lyrical_rclcpp:latest\n"
        "binarydeb_build.lyrical_rclcpp:latest\nbinarydeb_uR64_rcl:1.0\n"
        "binarydeb.dangling:<none>\nsourcedeb.dangling:<none>\n"
    )

    def runner(
        cmd: Sequence[str], timeout: float, input_text: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        recorded.append((list(cmd), timeout, input_text))
        if cmd[-2:] == ["--format", "{{.Repository}}:{{.Tag}}"]:
            return _ok(cmd, stdout=images_stdout)
        if cmd[-3:] == ["pgrep", "-f", "jenkins.war"]:
            return _ok(cmd, stdout="4242\n")
        if cmd[-3:-1] == ["-B1", "--output=avail"]:
            return _ok(cmd, stdout="Avail\n85899345920\n")
        if cmd[-4:] == ["docker", "volume", "ls", "-q"]:
            return _ok(cmd, stdout=f"{'a' * 64}\nnamed_cache\n")
        return _ok(cmd)

    ctx = DeadlineContext.from_timeout(45.5, clock=_StaticClock())
    adapter = ContainerDockerAdapter(runner=runner)
    assert isinstance(adapter, DockerPort)
    ag, reg, jk = (["docker", "exec", f"rosbf-{s}"] for s in ("agent-amd64", "registry", "jenkins"))

    adapter.prune_agent_docker(ctx, mode="warm-preserve")
    leafs = (
        "sourcedeb.lyrical_ament_package:latest",
        "binarydeb_task_generation.lyrical_rclcpp:latest",
        "binarydeb_build.lyrical_rclcpp:latest",
    )
    assert [c for c, _, _ in recorded] == [
        [*ag, "docker", "container", "prune", "-f"],
        [*ag, "docker", "volume", "prune", "-f"],
        [*ag, "docker", "images", "--format", "{{.Repository}}:{{.Tag}}"],
        [*ag, "docker", "rmi", "-f", *leafs],
        [*ag, "docker", "image", "prune", "-f"],
        [*ag, "docker", "builder", "prune", "-f", "--keep-storage", "20GB"],
    ]

    recorded.clear()
    adapter.prune_agent_docker(ctx, mode="cold-reset")
    assert [c for c, _, _ in recorded] == [
        [*ag, "docker", "system", "prune", "--all", "--volumes", "--force"],
        [*ag, "docker", "builder", "prune", "--all", "--force"],
        [*ag, "rm", "-rf", "--", "/home/jenkins-agent/.cache/ros-buildfarm-apt"],
    ]

    recorded.clear()
    adapter.garbage_collect_registry(ctx, delete_tags=("registry:5000/ros-buildfarm/base:old",))
    tag_dir = (
        "/var/lib/registry/docker/registry/v2/repositories/ros-buildfarm/base/_manifests/tags/old"
    )
    assert [c for c, _, _ in recorded] == [
        [*reg, "rm", "-rf", "--", tag_dir],
        [
            *reg,
            "bin/registry",
            "garbage-collect",
            "--delete-untagged",
            "/etc/docker/registry/config.yml",
        ],
    ]

    recorded.clear()
    adapter.restart_jenkins_service(ctx)
    assert adapter.sigkill_jenkins_jvm(ctx) == 4242
    adapter.start_jenkins_service(ctx)
    assert [c for c, _, _ in recorded] == [
        [*jk, "systemctl", "restart", "jenkins"],
        [*jk, "pgrep", "-f", "jenkins.war"],
        [*jk, "kill", "-9", "4242"],
        [*jk, "systemctl", "start", "jenkins"],
    ]
    assert adapter.get_free_disk_bytes(ctx, "rosbf-repo") == 85899345920
    assert adapter.count_agent_anonymous_volumes(ctx) == 1
    assert adapter.count_agent_ephemeral_binarydeb_images(ctx) == 3
    adapter.exec_command(
        ctx, "rosbf-repo", ["cat"], user="jenkins-agent", env={"A": "1"}, input_text="hi"
    )
    assert recorded[-1] == (
        ["docker", "exec", "-i", "-u", "jenkins-agent", "-e", "A=1", "rosbf-repo", "cat"],
        45.5,
        "hi",
    )

    with pytest.raises(DeadlineExceededError):
        adapter.restart_jenkins_service(DeadlineContext(50.0, clock=_StaticClock(100.0)))
    with pytest.raises(ValueError):
        adapter.prune_agent_docker(ctx, mode="bad")
    with pytest.raises(ValueError):
        adapter.garbage_collect_registry(ctx, delete_tags=("missing-colon",))

    def timeout_runner(cmd: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=list(cmd), timeout=timeout)

    with pytest.raises(DeadlineExceededError):
        ContainerDockerAdapter(runner=timeout_runner).restart_jenkins_service(ctx)
    fail = ContainerDockerAdapter(
        runner=lambda c, _t: subprocess.CompletedProcess(list(c), 1, stdout="", stderr="boom")
    )
    with pytest.raises(CommandExecutionError):
        fail.restart_jenkins_service(ctx)
