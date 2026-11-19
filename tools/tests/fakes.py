"""Reusable in-memory Protocol test doubles for buildfarm_tools orchestration tests."""

import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar

from buildfarm_tools import adapters as adp
from buildfarm_tools import core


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
    error: Exception | None = None
    on_invoke: Callable[[str, dict[str, Any] | None], int | None] | None = None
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

    def get_job_state(self, job_name: str) -> adp.JobState:
        self._rec("get_job_state", job_name, tag=job_name)
        self._guard()
        return self._job(job_name)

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
        self.set_job_state(job_name, enabled=cur.enabled, queued=cur.queued, running=cur.running)

    def delete_job(self, job_name: str) -> None:
        self._rec("delete_job", job_name, tag=job_name)
        self._guard("delete_job")
        self._job(job_name)
        self.jobs.pop(job_name, None)
        self.builds.pop(job_name, None)
        self.configs.pop(job_name, None)
        self.queue_items = [q for q in self.queue_items if q.job_name != job_name]

    def create_or_update_job(self, job_name: str, config_xml: str) -> None:
        self._rec("create_or_update_job", job_name, config_xml, tag=job_name)
        self._guard("create_or_update_job")
        tag = ET.fromstring(config_xml).tag
        if (old := self.configs.get(job_name)) is not None and ET.fromstring(old).tag != tag:
            self.builds.pop(job_name, None)
            self.jobs.pop(job_name, None)
        self.configs[job_name] = config_xml
        cur = self.jobs.get(job_name)
        self.set_job_state(
            job_name,
            enabled=cur.enabled if cur else True,
            queued=bool(cur and cur.queued),
            running=bool(cur and cur.running),
        )
