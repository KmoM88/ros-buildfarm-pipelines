"""Domain error hierarchy for buildfarm_tools."""

from collections.abc import Sequence


class BuildfarmError(Exception): ...


class SafetyViolationError(BuildfarmError): ...


class DeadlineExceededError(BuildfarmError): ...


class JenkinsOperationError(BuildfarmError): ...


class JenkinsEndpointBlockedError(JenkinsOperationError): ...


class StorageIntegrityError(BuildfarmError): ...


class CommandExecutionError(BuildfarmError):
    def __init__(self, cmd: Sequence[str], returncode: int, stderr: str, stdout: str = "") -> None:
        self.cmd, self.returncode = tuple(cmd), returncode
        self.stderr, self.stdout = stderr, stdout
        detail = stderr.strip() or stdout.strip() or "no output"
        super().__init__(f"Command failed (rc={returncode}): {' '.join(self.cmd)} — {detail}")
