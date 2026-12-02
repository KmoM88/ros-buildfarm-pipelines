"""Container Docker control-plane adapter for local headless buildfarm containers."""

import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from typing import Final, Protocol, runtime_checkable

from buildfarm_tools.core.deadline import DeadlineContext
from buildfarm_tools.core.errors import CommandExecutionError, DeadlineExceededError

JENKINS_CONTAINER: Final[str] = "rosbf-jenkins"
AGENT_CONTAINER: Final[str] = "rosbf-agent-amd64"
REPO_CONTAINER: Final[str] = "rosbf-repo"
REGISTRY_CONTAINER: Final[str] = "rosbf-registry"
REGISTRY_CONFIG_PATH: Final[str] = "/etc/docker/registry/config.yml"
REGISTRY_REPOS_DIR: Final[str] = "/var/lib/registry/docker/registry/v2/repositories"
AGENT_APT_CACHE_DIR: Final[str] = "/home/jenkins-agent/.cache/ros-buildfarm-apt"

_IDENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LEAF_IMAGE_RE = re.compile(r"^(sourcedeb|binarydeb_task_generation|binarydeb_build)\.")
_EPHEMERAL_BINARYDEB_RE = re.compile(r"^binarydeb(_|\.)")
_ANON_VOLUME_RE = re.compile(r"^[0-9a-f]{64}$")
_REPO_SEG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")

type CmdProc = subprocess.CompletedProcess[str]
type CommandRunner = Callable[..., CmdProc]
type StrEnv = Mapping[str, str] | None


def _default_command_runner(
    cmd: Sequence[str], timeout: float, input_text: str | None = None
) -> CmdProc:
    return subprocess.run(
        list(cmd),
        input=input_text,
        shell=False,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _registry_tag_dir(ref: str) -> str:
    cleaned = ref.strip()
    slash_idx, colon_idx = cleaned.rfind("/"), cleaned.rfind(":")
    if colon_idx <= slash_idx:
        raise ValueError(f"Invalid registry repo:tag reference: {ref!r}")
    repo_part, tag = cleaned[:colon_idx], cleaned[colon_idx + 1 :]
    if "/" in repo_part:
        first, rest = repo_part.split("/", 1)
        if ":" in first or "." in first or first == "localhost":
            repo_part = rest
    segs = repo_part.split("/") if repo_part else []
    if not segs or not _TAG_RE.match(tag) or not all(_REPO_SEG_RE.match(s) for s in segs):
        raise ValueError(f"Invalid registry repo:tag reference: {ref!r}")
    return f"{REGISTRY_REPOS_DIR}/{repo_part}/_manifests/tags/{tag}"


@runtime_checkable
class DockerPort(Protocol):
    def exec_command(
        self,
        ctx: DeadlineContext,
        container: str,
        cmd: Sequence[str],
        *,
        user: str | None = None,
        env: StrEnv = None,
        input_text: str | None = None,
        check: bool = True,
    ) -> CmdProc: ...
    def prune_agent_docker(self, ctx: DeadlineContext, mode: str = "warm-preserve") -> None: ...
    def garbage_collect_registry(
        self, ctx: DeadlineContext, delete_tags: Sequence[str] = ()
    ) -> None: ...
    def restart_jenkins_service(self, ctx: DeadlineContext) -> None: ...
    def sigkill_jenkins_jvm(self, ctx: DeadlineContext) -> int: ...
    def start_jenkins_service(self, ctx: DeadlineContext) -> None: ...
    def get_free_disk_bytes(self, ctx: DeadlineContext, container: str, path: str = "/") -> int: ...
    def count_agent_anonymous_volumes(self, ctx: DeadlineContext) -> int: ...
    def count_agent_ephemeral_binarydeb_images(self, ctx: DeadlineContext) -> int: ...


class ContainerDockerAdapter:
    def __init__(
        self,
        runner: CommandRunner | None = None,
        *,
        docker_bin: str = "docker",
        jenkins_container: str = JENKINS_CONTAINER,
        agent_container: str = AGENT_CONTAINER,
        registry_container: str = REGISTRY_CONTAINER,
    ) -> None:
        self._runner: CommandRunner = runner or _default_command_runner
        self._docker_bin = docker_bin
        self._jenkins_container = jenkins_container
        self._agent_container = agent_container
        self._registry_container = registry_container

    def exec_command(
        self,
        ctx: DeadlineContext,
        container: str,
        cmd: Sequence[str],
        *,
        user: str | None = None,
        env: StrEnv = None,
        input_text: str | None = None,
        check: bool = True,
    ) -> CmdProc:
        if not _IDENT_RE.match(container) or not cmd:
            raise ValueError(f"Invalid container {container!r} or empty command")
        if user is not None and not _IDENT_RE.match(user):
            raise ValueError(f"Invalid container user: {user!r}")
        timeout = ctx.remaining_seconds()
        argv: list[str] = [self._docker_bin, "exec"]
        if input_text is not None:
            argv.append("-i")
        if user is not None:
            argv.extend(("-u", user))
        for key, val in sorted((env or {}).items()):
            if not _ENV_KEY_RE.match(key):
                raise ValueError(f"Invalid environment variable name: {key!r}")
            argv.extend(("-e", f"{key}={val}"))
        argv.extend((container, *cmd))
        try:
            args = (argv, timeout) if input_text is None else (argv, timeout, input_text)
            proc = self._runner(*args)
        except subprocess.TimeoutExpired as exc:
            raise DeadlineExceededError(f"Timed out executing {' '.join(argv)}") from exc
        if check and proc.returncode != 0:
            raise CommandExecutionError(argv, proc.returncode, proc.stderr, proc.stdout)
        return proc

    def prune_agent_docker(self, ctx: DeadlineContext, mode: str = "warm-preserve") -> None:
        agent = self._agent_container
        if mode == "warm-preserve":
            self.exec_command(ctx, agent, ["docker", "container", "prune", "-f"])
            self.exec_command(ctx, agent, ["docker", "volume", "prune", "-f"])
            fmt = "{{.Repository}}:{{.Tag}}"
            listed = self.exec_command(ctx, agent, ["docker", "images", "--format", fmt])
            leaf_refs = [
                ref
                for s in listed.stdout.splitlines()
                if (ref := s.strip()) and _LEAF_IMAGE_RE.match(ref) and not ref.endswith(":<none>")
            ]
            if leaf_refs:
                self.exec_command(ctx, agent, ["docker", "rmi", "-f", *leaf_refs])
            self.exec_command(ctx, agent, ["docker", "image", "prune", "-f"])
            b_cmd = ["docker", "builder", "prune", "-f", "--keep-storage", "20GB"]
            self.exec_command(ctx, agent, b_cmd)
            return
        if mode == "cold-reset":
            sys_cmd = ["docker", "system", "prune", "--all", "--volumes", "--force"]
            self.exec_command(ctx, agent, sys_cmd)
            self.exec_command(ctx, agent, ["docker", "builder", "prune", "--all", "--force"])
            self.exec_command(ctx, agent, ["rm", "-rf", "--", AGENT_APT_CACHE_DIR])
            return
        raise ValueError(f"Unsupported agent docker prune mode: {mode!r}")

    def garbage_collect_registry(
        self, ctx: DeadlineContext, delete_tags: Sequence[str] = ()
    ) -> None:
        if tag_dirs := [_registry_tag_dir(ref) for ref in delete_tags]:
            self.exec_command(ctx, self._registry_container, ["rm", "-rf", "--", *tag_dirs])
        gc_cmd = ["bin/registry", "garbage-collect", "--delete-untagged", REGISTRY_CONFIG_PATH]
        self.exec_command(ctx, self._registry_container, gc_cmd)

    def restart_jenkins_service(self, ctx: DeadlineContext) -> None:
        self.exec_command(ctx, self._jenkins_container, ["systemctl", "restart", "jenkins"])

    def sigkill_jenkins_jvm(self, ctx: DeadlineContext) -> int:
        pgrep_cmd = ["pgrep", "-f", "jenkins.war"]
        proc = self.exec_command(ctx, self._jenkins_container, pgrep_cmd)
        pids = [line.strip() for line in proc.stdout.splitlines() if line.strip().isdigit()]
        if not pids:
            raise CommandExecutionError(pgrep_cmd, 1, "No running jenkins.war JVM PID found")
        pid = int(pids[0])
        self.exec_command(ctx, self._jenkins_container, ["kill", "-9", str(pid)])
        return pid

    def start_jenkins_service(self, ctx: DeadlineContext) -> None:
        self.exec_command(ctx, self._jenkins_container, ["systemctl", "start", "jenkins"])

    def get_free_disk_bytes(self, ctx: DeadlineContext, container: str, path: str = "/") -> int:
        df_cmd = ["df", "-B1", "--output=avail", path]
        proc = self.exec_command(ctx, container, df_cmd)
        lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        if not lines or not lines[-1].isdigit():
            raise CommandExecutionError(df_cmd, 1, f"Unexpected df output: {proc.stdout!r}")
        return int(lines[-1])

    def count_agent_anonymous_volumes(self, ctx: DeadlineContext) -> int:
        proc = self.exec_command(ctx, self._agent_container, ["docker", "volume", "ls", "-q"])
        return sum(1 for line in proc.stdout.splitlines() if _ANON_VOLUME_RE.match(line.strip()))

    def count_agent_ephemeral_binarydeb_images(self, ctx: DeadlineContext) -> int:
        cmd = ["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"]
        proc = self.exec_command(ctx, self._agent_container, cmd)
        return sum(
            1
            for s in proc.stdout.splitlines()
            if (ref := s.strip())
            and _EPHEMERAL_BINARYDEB_RE.match(ref)
            and not ref.endswith(":<none>")
        )
