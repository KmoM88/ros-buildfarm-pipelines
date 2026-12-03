"""Reusable in-memory Protocol test doubles for buildfarm_tools orchestration tests."""

import csv
import fnmatch
import io
import json
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from buildfarm_tools.adapters.artifact_store import FieldNames, Redactor, StrPath, _to_serializable
from buildfarm_tools.adapters.docker_adapter import CmdProc, StrEnv

type Ctx = core.DeadlineContext


@dataclass
class _RecordedFake:
    _prefix: ClassVar[str] = ""
    events: list[str] = field(default_factory=list, kw_only=True)
    event_log: list[str] | None = field(default=None, kw_only=True, repr=False)
    calls: list[tuple[Any, ...]] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        if self.event_log is not None:
            self.events = self.event_log
        else:
            self.event_log = self.events

    def _rec(self, op: str, *args: Any, tag: str = "") -> None:
        self.events.append(f"{self._prefix}.{op}:{tag}" if tag else f"{self._prefix}.{op}")
        self.calls.append((op, *args))


@dataclass
class FakeClock(_RecordedFake):
    _prefix: ClassVar[str] = "clock"
    now: float = 0.0
    on_sleep: Callable[[float], None] | None = None
    slept: list[float] = field(default_factory=list, init=False)

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError(f"sleep seconds must be non-negative, got {seconds}")
        self.slept.append(seconds)
        self.now += seconds
        self._rec("sleep", seconds, tag=f"{seconds:g}")
        if self.on_sleep is not None:
            self.on_sleep(seconds)


@dataclass
class FakeJenkinsAdapter(_RecordedFake):
    _prefix: ClassVar[str] = "jenkins"
    jobs: Any = field(default_factory=dict)
    builds: Any = field(default_factory=dict)
    configs: dict[str, str] = field(default_factory=dict)
    queue_items: list[adp.QueueItemInfo] = field(default_factory=list)
    quieting_down: bool = False
    allow_mutation: bool = True
    inventory: adp.ControllerInventory | None = None
    error: Exception | None = None
    on_invoke: Callable[[str, dict[str, Any] | None], int | None] | None = None
    consoles: dict[tuple[str, int], str] = field(default_factory=dict)
    _next_qid: int = field(default=1, init=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        raw_jobs, self.jobs = self.jobs, {}
        for item in raw_jobs.values() if isinstance(raw_jobs, Mapping) else raw_jobs:
            st = item if isinstance(item, adp.JobState) else adp.JobState(item, True, False, False)
            self.jobs[st.job_name] = st
        raw_builds, self.builds = self.builds, {}
        if isinstance(raw_builds, Mapping):
            for n, jb in raw_builds.items():
                self.builds[n] = (
                    dict(jb) if isinstance(jb, Mapping) else {r.build_number: r for r in jb}
                )
        else:
            for rec in raw_builds:
                self.add_build(rec)
        for name in self.configs:
            self.jobs.setdefault(name, adp.JobState(name, True, False, False))
        for name, _ in self.consoles:
            self.jobs.setdefault(name, adp.JobState(name, True, False, False))

    def set_job_state(
        self,
        name: str,
        *,
        enabled: bool = True,
        queued: bool = False,
        running: bool = False,
        last_build_number: int | None = None,
    ) -> adp.JobState:
        jb = self.builds.get(name)
        last = last_build_number if last_build_number is not None else (max(jb) if jb else None)
        self.jobs[name] = st = adp.JobState(name, enabled, queued, running, last)
        return st

    def add_build(self, record: core.BuildRecord) -> None:
        jb = self.builds.setdefault(record.job_name, {})
        jb[record.build_number] = record
        cur = self.jobs.get(record.job_name)
        run = (record.status == "RUNNING") or bool(cur and cur.running)
        self.set_job_state(
            record.job_name,
            enabled=cur.enabled if cur else True,
            queued=bool(cur and cur.queued),
            running=run,
        )

    def _guard(self, mutating_op: str | None = None) -> None:
        if mutating_op is not None and not self.allow_mutation:
            raise core.SafetyViolationError(f"Mutations disabled: {mutating_op}")
        if self.error is not None:
            raise self.error

    def _job(self, job_name: str) -> adp.JobState:
        if job_name not in self.jobs:
            raise core.JenkinsOperationError(f"Unknown Jenkins job: {job_name}")
        return self.jobs[job_name]

    def list_job_names(self) -> list[str]:
        self._rec("list_job_names")
        self._guard()
        return list(self.jobs)

    def get_controller_inventory(self) -> adp.ControllerInventory:
        self._rec("get_controller_inventory")
        self._guard()
        if self.inventory is not None:
            return self.inventory
        return adp.ControllerInventory(
            version="2.580.1",
            quieting_down=self.quieting_down,
            views=("All",),
            installed_plugins={},
            label_executors={"buildagent": 2},
            total_executors=2,
            online_nodes=1,
            total_nodes=1,
        )

    def get_job_state(self, job_name: str) -> adp.JobState:
        self._rec("get_job_state", job_name, tag=job_name)
        self._guard()
        return self._job(job_name)

    def get_job_config(self, job_name: str) -> str:
        self._rec("get_job_config", job_name, tag=job_name)
        self._guard()
        self._job(job_name)
        if (cfg := self.configs.get(job_name)) is None:
            raise core.JenkinsOperationError(f"Unknown Jenkins job: {job_name}")
        return cfg

    def get_recent_build_numbers(self, job_name: str, limit: int | None = 10) -> list[int]:
        self._rec("get_recent_build_numbers", job_name, limit, tag=job_name)
        self._guard()
        self._job(job_name)
        nums = sorted(self.builds.get(job_name, ()), reverse=True)
        return [] if limit == 0 else (nums[:limit] if limit is not None else nums)

    def get_build_record(self, job_name: str, build_number: int) -> core.BuildRecord:
        self._rec("get_build_record", job_name, build_number, tag=f"{job_name}#{build_number}")
        self._guard()
        self._job(job_name)
        if (rec := self.builds.get(job_name, {}).get(build_number)) is None:
            raise core.JenkinsOperationError(f"Unknown build {job_name}#{build_number}")
        return rec

    def get_build_console(self, job_name: str, build_number: int) -> str:
        if build_number < 1:
            raise ValueError(f"build_number must be >= 1, got {build_number}")
        self._rec("get_build_console", job_name, build_number, tag=f"{job_name}#{build_number}")
        self._guard()
        self._job(job_name)
        if (job_name, build_number) not in self.consoles and build_number not in self.builds.get(
            job_name, {}
        ):
            raise core.JenkinsOperationError(f"Unknown build {job_name}#{build_number}")
        return self.consoles.get((job_name, build_number), "")

    def get_queue_items(self) -> list[adp.QueueItemInfo]:
        self._rec("get_queue_items")
        self._guard()
        return list(self.queue_items)

    def is_quieting_down(self) -> bool:
        self._rec("is_quieting_down")
        self._guard()
        return self.quieting_down

    def quiet_down(self) -> None:
        self._rec("quiet_down")
        self._guard("quiet_down")
        self.quieting_down = True

    def cancel_quiet_down(self) -> None:
        self._rec("cancel_quiet_down")
        self._guard("cancel_quiet_down")
        self.quieting_down = False

    def restart_controller(self) -> None:
        self._rec("restart_controller")
        self._guard("restart_controller")

    def invoke_job(self, job_name: str, params: Mapping[str, Any] | None = None) -> int | None:
        p = dict(params) if params is not None else None
        self._rec("invoke_job", job_name, p, tag=job_name)
        self._guard("invoke_job")
        cur = self._job(job_name)
        if self.on_invoke is not None:
            return self.on_invoke(job_name, p)
        qid, self._next_qid = self._next_qid, self._next_qid + 1
        self.queue_items.append(adp.QueueItemInfo(qid, job_name, buildable=not self.quieting_down))
        self.set_job_state(job_name, enabled=cur.enabled, queued=True, running=cur.running)
        return qid

    def delete_build(self, job_name: str, build_number: int) -> None:
        self._rec("delete_build", job_name, build_number, tag=f"{job_name}#{build_number}")
        self._guard("delete_build")
        cur, jb = self._job(job_name), self.builds.get(job_name, {})
        if build_number not in jb:
            raise core.JenkinsOperationError(f"Unknown build {job_name}#{build_number}")
        del jb[build_number]
        self.consoles.pop((job_name, build_number), None)
        self.set_job_state(job_name, enabled=cur.enabled, queued=cur.queued, running=cur.running)

    def delete_job(self, job_name: str) -> None:
        self._rec("delete_job", job_name, tag=job_name)
        self._guard("delete_job")
        self._job(job_name)
        self.jobs.pop(job_name, None)
        self.builds.pop(job_name, None)
        self.configs.pop(job_name, None)
        for key in [k for k in self.consoles if k[0] == job_name]:
            self.consoles.pop(key, None)
        self.queue_items = [q for q in self.queue_items if q.job_name != job_name]

    def create_or_update_job(self, job_name: str, config_xml: str) -> None:
        self._rec("create_or_update_job", job_name, config_xml, tag=job_name)
        self._guard("create_or_update_job")
        tag = ET.fromstring(config_xml).tag
        if (old := self.configs.get(job_name)) is not None and ET.fromstring(old).tag != tag:
            self.builds.pop(job_name, None)
            self.jobs.pop(job_name, None)
            for key in [k for k in self.consoles if k[0] == job_name]:
                self.consoles.pop(key, None)
        self.configs[job_name] = config_xml
        cur = self.jobs.get(job_name)
        self.set_job_state(
            job_name,
            enabled=cur.enabled if cur else True,
            queued=bool(cur and cur.queued),
            running=bool(cur and cur.running),
        )


@dataclass
class FakeDockerAdapter(_RecordedFake):
    _prefix: ClassVar[str] = "docker"
    free_disk_bytes: int | Mapping[str, int] = 100 * 1024**3
    anonymous_volumes: int = 0
    ephemeral_binarydeb_images: int = 0
    jenkins_jvm_pid: int = 4242
    jenkins_running: bool = True
    exec_handler: Callable[..., CmdProc] | None = None
    on_chaos: Callable[[str], None] | None = None

    def exec_command(
        self,
        ctx: Ctx,
        container: str,
        cmd: Sequence[str],
        *,
        user: str | None = None,
        env: StrEnv = None,
        input_text: str | None = None,
        check: bool = True,
    ) -> CmdProc:
        ctx.check()
        argv = list(cmd)
        self._rec(
            "exec_command", container, argv, user, env, input_text, tag=f"{container}:{argv[0]}"
        )
        proc = (
            self.exec_handler(container, argv, user=user, env=env, input_text=input_text)
            if self.exec_handler
            else subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        )
        if check and proc.returncode != 0:
            raise core.CommandExecutionError(argv, proc.returncode, proc.stderr, proc.stdout)
        return proc

    def prune_agent_docker(self, ctx: Ctx, mode: str = "warm-preserve") -> None:
        if mode not in {"warm-preserve", "cold-reset"}:
            raise ValueError(f"Unsupported prune mode: {mode!r}")
        ctx.check()
        self.anonymous_volumes = 0
        self.ephemeral_binarydeb_images = 0
        self._rec("prune_agent_docker", mode, tag=mode)

    def garbage_collect_registry(self, ctx: Ctx, delete_tags: Sequence[str] = ()) -> None:
        ctx.check()
        self._rec("garbage_collect_registry", tuple(delete_tags))

    def restart_jenkins_service(self, ctx: Ctx) -> None:
        ctx.check()
        self.jenkins_running = True
        self._rec("restart_jenkins_service")
        if self.on_chaos:
            self.on_chaos("restart")

    def sigkill_jenkins_jvm(self, ctx: Ctx) -> int:
        ctx.check()
        self._rec("sigkill_jenkins_jvm")
        if not self.jenkins_running:
            raise core.CommandExecutionError(["pgrep", "-f", "jenkins.war"], 1, "No jenkins JVM")
        self.jenkins_running = False
        if self.on_chaos:
            self.on_chaos("sigkill")
        return self.jenkins_jvm_pid

    def start_jenkins_service(self, ctx: Ctx) -> None:
        ctx.check()
        self.jenkins_running = True
        self._rec("start_jenkins_service")
        if self.on_chaos:
            self.on_chaos("start")

    def get_free_disk_bytes(self, ctx: Ctx, container: str, path: str = "/") -> int:
        ctx.check()
        self._rec("get_free_disk_bytes", container, path, tag=f"{container}:{path}")
        if isinstance(self.free_disk_bytes, Mapping):
            return self.free_disk_bytes.get(container, 100 * 1024**3)
        return int(self.free_disk_bytes)

    def count_agent_anonymous_volumes(self, ctx: Ctx) -> int:
        ctx.check()
        self._rec("count_agent_anonymous_volumes")
        return self.anonymous_volumes

    def count_agent_ephemeral_binarydeb_images(self, ctx: Ctx) -> int:
        ctx.check()
        self._rec("count_agent_ephemeral_binarydeb_images")
        return self.ephemeral_binarydeb_images


@dataclass
class FakeRepreproAdapter(_RecordedFake):
    _prefix: ClassVar[str] = "reprepro"
    packages: Mapping[str, Iterable[str]] = field(default_factory=dict)
    incoming_entries: Sequence[str] = ()
    integrity_ok: bool = True

    def __post_init__(self) -> None:
        super().__post_init__()
        self.packages = {s: set(self.packages.get(s, ())) for s in adp.SUITE_REPOS}
        self.incoming_entries = list(self.incoming_entries)

    def remove_source(
        self, ctx: Ctx, suite_repo: str, source_package: str, codename: str = adp.DEFAULT_CODENAME
    ) -> None:
        core.SafetyPolicy.validate_reprepro_operation(source_package)
        ctx.check()
        self.packages[suite_repo].discard(source_package)
        self._rec(
            "remove_source",
            suite_repo,
            source_package,
            codename,
            tag=f"{suite_repo}:{source_package}",
        )

    def remove_matched(
        self,
        ctx: Ctx,
        pattern: str = "ros-lyrical-*",
        *,
        codename: str = adp.DEFAULT_CODENAME,
        suite_repos: Sequence[str] = adp.SUITE_REPOS,
    ) -> None:
        core.SafetyPolicy.validate_reprepro_operation(pattern)
        ctx.check()
        for s in suite_repos:
            self.packages[s] = {p for p in self.packages[s] if not fnmatch.fnmatchcase(p, pattern)}
        self._rec("remove_matched", pattern, codename, tuple(suite_repos), tag=pattern)

    def delete_unreferenced_and_clear_vanished(
        self, ctx: Ctx, *, suite_repos: Sequence[str] = adp.SUITE_REPOS
    ) -> None:
        ctx.check()
        self._rec("delete_unreferenced_and_clear_vanished", tuple(suite_repos))

    def verify_integrity(self, ctx: Ctx, *, suite_repos: Sequence[str] = adp.SUITE_REPOS) -> None:
        ctx.check()
        self._rec("verify_integrity", tuple(suite_repos))
        if not self.integrity_ok:
            raise core.StorageIntegrityError("reprepro integrity check failed")

    def list_packages(
        self,
        ctx: Ctx,
        suite_repo: str,
        codename: str = adp.DEFAULT_CODENAME,
        *,
        architecture: str | None = None,
    ) -> list[str]:
        ctx.check()
        self._rec(
            "list_packages", suite_repo, codename, architecture, tag=f"{suite_repo}:{codename}"
        )
        return sorted(self.packages[suite_repo])

    def prune_incoming_queue(
        self, ctx: Ctx, max_age_minutes: int = 60, *, queue_dir: str = adp.INCOMING_QUEUE_DIR
    ) -> list[str]:
        core.SafetyPolicy.validate_reprepro_operation(queue_dir)
        ctx.check()
        pruned, self.incoming_entries = list(self.incoming_entries), []
        self._rec("prune_incoming_queue", max_age_minutes, queue_dir)
        return pruned


@dataclass
class FakeArtifactStore(_RecordedFake):
    _prefix: ClassVar[str] = "artifact_store"
    base_dir: StrPath = "/virtual/artifacts"
    redactor: Redactor = None
    files: dict[str, str] = field(default_factory=dict, init=False)

    def _put(self, key: str, content: str, redactor: Redactor) -> Path:
        active = redactor if redactor is not None else self.redactor
        self.files[key] = active.scrub(content) if active is not None else content
        return Path(self.base_dir) / key

    def write_json(self, path: StrPath, payload: Any, *, redactor: Redactor = None) -> Path:
        key = Path(path).as_posix()
        self._rec("write_json", key, tag=key)
        return self._put(
            key, f"{json.dumps(_to_serializable(payload), indent=2, sort_keys=True)}\n", redactor
        )

    def read_json(self, path: StrPath) -> dict[str, Any] | None:
        key = Path(path).as_posix()
        self._rec("read_json", key, tag=key)
        return json.loads(raw) if (raw := self.files.get(key)) is not None else None

    def append_jsonl(self, path: StrPath, record: Any, *, redactor: Redactor = None) -> Path:
        key = Path(path).as_posix()
        self._rec("append_jsonl", key, tag=key)
        cur = self.files.get(key, "")
        return self._put(
            key, f"{cur}{json.dumps(_to_serializable(record), sort_keys=True)}\n", redactor
        )

    def read_jsonl(self, path: StrPath) -> list[dict[str, Any]]:
        key = Path(path).as_posix()
        self._rec("read_jsonl", key, tag=key)
        return [
            json.loads(s) for line in self.files.get(key, "").splitlines() if (s := line.strip())
        ]

    def write_csv(
        self,
        path: StrPath,
        rows: Sequence[Any],
        *,
        fieldnames: FieldNames = None,
        redactor: Redactor = None,
    ) -> Path:
        key = Path(path).as_posix()
        self._rec("write_csv", key, tag=key)
        drows = [_to_serializable(r) for r in rows]
        cols = list(fieldnames if fieldnames is not None else (drows[0] if drows else ()))
        buf = io.StringIO()
        if cols:
            w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
            w.writeheader()
            w.writerows(drows)
        return self._put(key, buf.getvalue(), redactor)

    def write_markdown(self, path: StrPath, content: str, *, redactor: Redactor = None) -> Path:
        key = Path(path).as_posix()
        self._rec("write_markdown", key, tag=key)
        return self._put(key, content, redactor)


@dataclass
class FakeSecretsProvisioner(_RecordedFake):
    _prefix: ClassVar[str] = "secrets"
    secrets_dir: StrPath = "/virtual/secrets"
    admin_username: str = "admin"
    admin_password: str = "fake-admin-secret-token"
    redactor: adp.RedactingFilter | None = None

    def provision(
        self, ctx: Ctx, *, jenkins_url: str = "http://jenkins:8080", force: bool = False
    ) -> adp.ProvisionedSecrets:
        ctx.check()
        self._rec("provision", jenkins_url, force, tag=jenkins_url)
        if self.redactor is not None:
            self.redactor.register_secret(self.admin_password)
        base = Path(self.secrets_dir)
        gpg = "-----BEGIN PGP PUBLIC KEY BLOCK-----\nFAKE\n-----END PGP PUBLIC KEY BLOCK-----\n"
        return adp.ProvisionedSecrets(
            self.admin_username,
            self.admin_password,
            gpg,
            "A" * 40,
            base / "data_bags",
            base / "jenkins.ini",
        )
