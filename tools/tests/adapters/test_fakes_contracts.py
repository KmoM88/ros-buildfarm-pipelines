"""Contract tests for reusable in-memory Layer 4 Protocol test doubles."""

import time

import pytest

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from tests.fakes import FakeClock, FakeJenkinsAdapter


def test_fake_clock_advances_deadline_and_sleep_hooks_without_real_sleep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        time, "sleep", lambda _s: (_ for _ in ()).throw(AssertionError("real sleep"))
    )
    events: list[str] = []
    jenkins = FakeJenkinsAdapter(jobs=("Lrel_import-package",), events=events)
    jenkins.set_job_state("Lrel_import-package", running=True)
    clock = FakeClock(
        10.0,
        on_sleep=lambda _dt: jenkins.set_job_state("Lrel_import-package", running=False),
        events=events,
    )
    assert isinstance(clock, core.Clock)
    ctx = core.DeadlineContext.from_timeout(5.0, clock=clock)
    assert jenkins.get_job_state("Lrel_import-package").running is True
    ctx.sleep(2.0)
    assert jenkins.get_job_state("Lrel_import-package").running is False
    assert clock.monotonic() == pytest.approx(12.0)
    ctx.sleep(10.0)
    assert clock.slept == [2.0, 3.0]
    assert events[:2] == [
        "jenkins.get_job_state:Lrel_import-package",
        "clock.sleep:2",
    ]
    with pytest.raises(core.DeadlineExceededError):
        ctx.check()


def test_fake_jenkins_adapter_satisfies_protocol_and_mutation_contracts() -> None:
    events: list[str] = []
    rec = core.BuildRecord(
        "Lbin_uR64__rcl", 1, "SUCCESS", 12.5, sections=(core.SectionTiming("build", 9.0),)
    )
    jenkins = FakeJenkinsAdapter(builds=(rec,), event_log=events)
    assert isinstance(jenkins, adp.JenkinsPort)
    assert jenkins.get_build_record("Lbin_uR64__rcl", 1) == rec
    jenkins.delete_build("Lbin_uR64__rcl", 1)
    assert events == [
        "jenkins.get_build_record:Lbin_uR64__rcl#1",
        "jenkins.delete_build:Lbin_uR64__rcl#1",
    ]

    jenkins.create_or_update_job("pkg", "<project/>")
    jenkins.add_build(core.BuildRecord("pkg", 2, "SUCCESS", 4.0))
    assert jenkins.list_job_names() == ["Lbin_uR64__rcl", "pkg"]
    assert jenkins.get_recent_build_numbers("pkg") == [2]
    jenkins.quiet_down()
    assert jenkins.is_quieting_down() is True and jenkins.invoke_job("pkg", {"a": 1}) == 1
    assert len(jenkins.get_queue_items()) == 1
    jenkins.cancel_quiet_down()
    jenkins.create_or_update_job("pkg", "<flow-definition/>")
    assert jenkins.get_recent_build_numbers("pkg") == []
    jenkins.delete_job("pkg")
    with pytest.raises(core.SafetyViolationError):
        FakeJenkinsAdapter(allow_mutation=False).quiet_down()
