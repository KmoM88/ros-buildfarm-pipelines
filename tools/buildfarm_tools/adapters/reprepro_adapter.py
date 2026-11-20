"""Flock-serialized reprepro APT repository adapter inside rosbf-repo."""

import posixpath
import re
import subprocess
from collections.abc import Sequence
from typing import Final, Protocol, runtime_checkable

from buildfarm_tools.adapters.docker_adapter import REPO_CONTAINER, DockerPort
from buildfarm_tools.core.deadline import DeadlineContext
from buildfarm_tools.core.errors import (
    CommandExecutionError,
    SafetyViolationError,
    StorageIntegrityError,
)
from buildfarm_tools.core.safety_policy import SafetyPolicy

SUITE_REPOS: Final[tuple[str, ...]] = ("building", "testing", "main")
DEFAULT_CODENAME: Final[str] = "resolute"
REPREPRO_BASE_DIR: Final[str] = "/var/repos/ubuntu"
QUEUE_ROOT_DIR: Final[str] = "/var/repos/ubuntu/building/queue"
INCOMING_QUEUE_DIR: Final[str] = f"{QUEUE_ROOT_DIR}/{DEFAULT_CODENAME}"

_CODENAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_FIND_DEPTH = ("-mindepth", "1", "-maxdepth", "1", "-type", "d")
_FIND_RM = ("-print", "-exec", "rm", "-rf", "--", "{}", "+")


def _validate_suite_repo(suite_repo: str) -> None:
    SafetyPolicy.validate_reprepro_operation(suite_repo)
    if suite_repo not in SUITE_REPOS:
        raise ValueError(f"Unsupported suite_repo {suite_repo!r}; expected one of {SUITE_REPOS}")


def _validate_codename(codename: str) -> None:
    SafetyPolicy.validate_reprepro_operation(codename)
    if not _CODENAME_RE.match(codename):
        raise ValueError(f"Invalid Ubuntu suite codename: {codename!r}")


@runtime_checkable
class RepreproPort(Protocol):
    def remove_source(
        self,
        ctx: DeadlineContext,
        suite_repo: str,
        source_package: str,
        codename: str = DEFAULT_CODENAME,
    ) -> None: ...
    def remove_matched(
        self,
        ctx: DeadlineContext,
        pattern: str = "ros-lyrical-*",
        *,
        codename: str = DEFAULT_CODENAME,
        suite_repos: Sequence[str] = SUITE_REPOS,
    ) -> None: ...
    def delete_unreferenced_and_clear_vanished(
        self, ctx: DeadlineContext, *, suite_repos: Sequence[str] = SUITE_REPOS
    ) -> None: ...
    def verify_integrity(
        self, ctx: DeadlineContext, *, suite_repos: Sequence[str] = SUITE_REPOS
    ) -> None: ...
    def list_packages(
        self,
        ctx: DeadlineContext,
        suite_repo: str,
        codename: str = DEFAULT_CODENAME,
        *,
        architecture: str | None = None,
    ) -> list[str]: ...
    def prune_incoming_queue(
        self,
        ctx: DeadlineContext,
        max_age_minutes: int = 60,
        *,
        queue_dir: str = INCOMING_QUEUE_DIR,
    ) -> list[str]: ...


class ContainerRepreproAdapter:
    def __init__(
        self,
        docker: DockerPort,
        *,
        repo_container: str = REPO_CONTAINER,
        repo_user: str = "jenkins-agent",
    ) -> None:
        self._docker = docker
        self._repo_container = repo_container
        self._repo_user = repo_user

    def _run_reprepro(
        self, ctx: DeadlineContext, suite_repo: str, args: Sequence[str]
    ) -> subprocess.CompletedProcess[str]:
        _validate_suite_repo(suite_repo)
        for arg in args:
            SafetyPolicy.validate_reprepro_operation(arg)
        repo_dir, timeout_s = f"{REPREPRO_BASE_DIR}/{suite_repo}", str(ctx.remaining_int_seconds())
        cmd = ["flock", "--timeout", timeout_s, f"{repo_dir}/lock", "reprepro", "-b", repo_dir]
        return self._docker.exec_command(
            ctx, self._repo_container, [*cmd, *args], user=self._repo_user
        )

    def remove_source(
        self,
        ctx: DeadlineContext,
        suite_repo: str,
        source_package: str,
        codename: str = DEFAULT_CODENAME,
    ) -> None:
        _validate_codename(codename)
        SafetyPolicy.validate_reprepro_operation(source_package)
        self._run_reprepro(ctx, suite_repo, ["removesrc", codename, source_package])

    def remove_matched(
        self,
        ctx: DeadlineContext,
        pattern: str = "ros-lyrical-*",
        *,
        codename: str = DEFAULT_CODENAME,
        suite_repos: Sequence[str] = SUITE_REPOS,
    ) -> None:
        _validate_codename(codename)
        SafetyPolicy.validate_reprepro_operation(pattern)
        for suite_repo in suite_repos:
            self._run_reprepro(ctx, suite_repo, ["removematched", codename, pattern])

    def delete_unreferenced_and_clear_vanished(
        self, ctx: DeadlineContext, *, suite_repos: Sequence[str] = SUITE_REPOS
    ) -> None:
        for suite_repo in suite_repos:
            self._run_reprepro(ctx, suite_repo, ["deleteunreferenced"])
            self._run_reprepro(ctx, suite_repo, ["clearvanished"])

    def verify_integrity(
        self, ctx: DeadlineContext, *, suite_repos: Sequence[str] = SUITE_REPOS
    ) -> None:
        for suite_repo in suite_repos:
            try:
                self._run_reprepro(ctx, suite_repo, ["checkpool"])
                self._run_reprepro(ctx, suite_repo, ["check"])
            except CommandExecutionError as exc:
                raise StorageIntegrityError(
                    f"reprepro integrity check failed for {suite_repo}: {exc}"
                ) from exc

    def list_packages(
        self,
        ctx: DeadlineContext,
        suite_repo: str,
        codename: str = DEFAULT_CODENAME,
        *,
        architecture: str | None = None,
    ) -> list[str]:
        _validate_codename(codename)
        args: list[str] = []
        if architecture is not None:
            SafetyPolicy.validate_reprepro_operation(architecture)
            args.extend(("-A", architecture))
        proc = self._run_reprepro(ctx, suite_repo, [*args, "list", codename])
        return sorted(
            {
                rhs.split()[0]
                for line in proc.stdout.splitlines()
                if (rhs := line.split(":", 1)[-1].strip())
            }
        )

    def prune_incoming_queue(
        self,
        ctx: DeadlineContext,
        max_age_minutes: int = 60,
        *,
        queue_dir: str = INCOMING_QUEUE_DIR,
    ) -> list[str]:
        SafetyPolicy.validate_reprepro_operation(queue_dir)
        norm = posixpath.normpath(queue_dir)
        if norm != QUEUE_ROOT_DIR and not norm.startswith(f"{QUEUE_ROOT_DIR}/"):
            raise SafetyViolationError(
                f"Incoming queue prune path must stay under {QUEUE_ROOT_DIR}: {queue_dir!r}"
            )
        if max_age_minutes < 1:
            raise ValueError(f"max_age_minutes must be >= 1, got {max_age_minutes}")
        lock_file, timeout_s = (
            f"{REPREPRO_BASE_DIR}/building/lock",
            str(ctx.remaining_int_seconds()),
        )
        cmd = [
            "flock",
            "--timeout",
            timeout_s,
            lock_file,
            "find",
            norm,
            *_FIND_DEPTH,
            "-mmin",
            f"+{max_age_minutes}",
            *_FIND_RM,
        ]
        proc = self._docker.exec_command(
            ctx, self._repo_container, cmd, user=self._repo_user, check=False
        )
        if proc.returncode != 0:
            if "No such file or directory" in proc.stderr:
                return []
            raise CommandExecutionError(cmd, proc.returncode, proc.stderr, proc.stdout)
        return [line.strip() for line in proc.stdout.splitlines() if line.strip()]
