"""Contract tests for reusable in-memory Layer 4 Protocol test doubles."""

import time

import pytest

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from tests.fakes import (
    FakeArtifactStore,
    FakeClock,
    FakeDockerAdapter,
    FakeJenkinsAdapter,
    FakeRepreproAdapter,
    FakeSecretsProvisioner,
)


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
    assert jenkins.get_job_config("pkg") == "<project/>"
    assert jenkins.get_build_console("pkg", 2) == ""
    jenkins.consoles[("pkg", 2)] = "Resuming build after Jenkins restart\n"
    assert "Resuming build" in jenkins.get_build_console("pkg", 2)
    assert "jenkins.get_job_config:pkg" in events and "jenkins.get_build_console:pkg#2" in events
    with pytest.raises(ValueError, match="build_number"):
        jenkins.get_build_console("pkg", 0)
    for bad_op in (
        lambda: jenkins.get_job_config("missing"),
        lambda: jenkins.get_build_console("pkg", 99),
    ):
        with pytest.raises(core.JenkinsOperationError):
            bad_op()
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


def test_docker_reprepro_artifact_store_and_secrets_fakes_and_event_ordering() -> None:
    events: list[str] = []
    red = adp.RedactingFilter()
    ctx = core.DeadlineContext.from_timeout(30.0, clock=FakeClock(50.0, events=events))
    jenkins = FakeJenkinsAdapter(
        builds=(core.BuildRecord("Lbin_uR64__rcl", 1, "SUCCESS", 12.5),), events=events
    )
    docker = FakeDockerAdapter(anonymous_volumes=3, free_disk_bytes=80 * 1024**3, events=events)
    reprepro = FakeRepreproAdapter(
        packages={"building": ("ros-lyrical-rcl", "python3-colcon-core")},
        incoming_entries=("/var/repos/ubuntu/building/queue/resolute/j1",),
        events=events,
    )
    store, secrets = (
        FakeArtifactStore(redactor=red, events=events),
        FakeSecretsProvisioner(redactor=red, events=events),
    )
    assert isinstance(docker, adp.DockerPort) and isinstance(reprepro, adp.RepreproPort)
    assert isinstance(store, adp.ArtifactStorePort) and isinstance(secrets, adp.SecretsPort)

    prov = secrets.provision(ctx)
    store.write_json("prod.json", {"secret": prov.admin_password})
    assert store.read_json("prod.json") == {"secret": "[REDACTED]"}
    store.append_jsonl("builds.jsonl", jenkins.get_build_record("Lbin_uR64__rcl", 1))
    jenkins.delete_build("Lbin_uR64__rcl", 1)
    assert events.index("artifact_store.append_jsonl:builds.jsonl") < events.index(
        "jenkins.delete_build:Lbin_uR64__rcl#1"
    )
    store.write_csv("waves.csv", (core.WaveSummary("W1", core.DockerMode.BASELINE, 13, 13, 100.0),))
    store.write_markdown("report.md", f"tok={prov.admin_password}\n")
    assert len(store.read_jsonl("builds.jsonl")) == 1 and "[REDACTED]" in store.files["report.md"]

    assert docker.exec_command(ctx, "rosbf-repo", ["true"]).returncode == 0
    docker.prune_agent_docker(ctx, mode="warm-preserve")
    assert (
        docker.count_agent_anonymous_volumes(ctx) == 0
        and docker.get_free_disk_bytes(ctx, "rosbf-repo") == 80 * 1024**3
    )
    docker.garbage_collect_registry(ctx, delete_tags=("registry:5000/a:b",))
    docker.restart_jenkins_service(ctx)
    assert docker.sigkill_jenkins_jvm(ctx) == 4242
    docker.start_jenkins_service(ctx)

    assert reprepro.prune_incoming_queue(ctx) == ["/var/repos/ubuntu/building/queue/resolute/j1"]
    reprepro.remove_matched(ctx, "ros-lyrical-*")
    reprepro.delete_unreferenced_and_clear_vanished(ctx)
    reprepro.verify_integrity(ctx)
    assert reprepro.list_packages(ctx, "building") == ["python3-colcon-core"]
    reprepro.remove_source(ctx, "building", "python3-colcon-core")
    reprepro.integrity_ok = False
    with pytest.raises(core.StorageIntegrityError):
        reprepro.verify_integrity(ctx)
