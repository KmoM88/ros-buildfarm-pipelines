"""Hermetic unit tests for StorageManager drain barriers, export-before-prune, and watermarks."""

from collections.abc import Mapping

import pytest

from buildfarm_tools import adapters as adp
from buildfarm_tools import core
from buildfarm_tools.orchestration import PRUNED_BUILDS_ARTIFACT, StorageManager
from tests import fakes


def _watermark_fixture(
    free: int | Mapping[str, int], builds: tuple[core.BuildRecord, ...] = ()
) -> tuple[StorageManager, fakes.FakeJenkinsAdapter, list[str]]:
    ev: list[str] = []
    jenkins = fakes.FakeJenkinsAdapter(events=ev, builds=builds)
    docker = fakes.FakeDockerAdapter(free_disk_bytes=free, anonymous_volumes=4, events=ev)
    reprepro, store = fakes.FakeRepreproAdapter(events=ev), fakes.FakeArtifactStore(events=ev)
    return StorageManager(jenkins, docker, reprepro, store), jenkins, ev


def test_repo_job_drain_barrier_blocks_prune_and_reset_and_raises_on_timeout() -> None:
    events: list[str] = []
    sync_job = "Lrel_sync-packages-to-testing_resolute_amd64"
    jobs = (
        adp.JobState("Lrel_import-package", True, False, True),
        adp.JobState(sync_job, True, True, False),
        adp.JobState("import_upstream", True, False, False),
    )
    jenkins = fakes.FakeJenkinsAdapter(
        events=events, jobs=jobs, queue_items=[adp.QueueItemInfo(1, sync_job)]
    )
    pkgs = {"building": {"ros-lyrical-rclcpp", "ros-bootstrap"}, "testing": {"ros-lyrical-rclcpp"}}
    reprepro = fakes.FakeRepreproAdapter(
        events=events, packages=pkgs, incoming_entries=["Lbin_uR64__rclcpp__1"]
    )
    steps = 0

    def _advance(_: float) -> None:
        nonlocal steps
        steps += 1
        if steps == 1:
            jenkins.set_job_state("Lrel_import-package", running=False)
        else:
            jenkins.set_job_state(sync_job, queued=False)
            jenkins.queue_items.clear()

    clock = fakes.FakeClock(0.0, on_sleep=_advance, events=events)
    docker, store = fakes.FakeDockerAdapter(events=events), fakes.FakeArtifactStore(events=events)
    mgr = StorageManager(jenkins, docker, reprepro, store)
    ctx = core.DeadlineContext.from_timeout(20.0, clock=clock)

    assert mgr.prune_apt_incoming(ctx) == ["Lbin_uR64__rclcpp__1"]
    assert events[: events.index("reprepro.prune_incoming_queue")].count("clock.sleep:2") == 2

    mgr.reset_apt_wave(ctx)
    assert reprepro.packages["building"] == {"ros-bootstrap"} and not reprepro.packages["testing"]
    assert events[-3:] == [
        "reprepro.remove_matched:ros-lyrical-*",
        "reprepro.delete_unreferenced_and_clear_vanished",
        "reprepro.verify_integrity",
    ]

    stuck_ev: list[str] = []
    stuck_j = fakes.FakeJenkinsAdapter(
        events=stuck_ev, jobs=(adp.JobState("Lrel_import-package", True, False, True),)
    )
    stuck_mgr = StorageManager(
        stuck_j,
        fakes.FakeDockerAdapter(),
        fakes.FakeRepreproAdapter(events=stuck_ev),
        fakes.FakeArtifactStore(),
    )
    with pytest.raises(core.DeadlineExceededError):
        stuck_mgr.reset_apt_wave(core.DeadlineContext.from_timeout(3.0, clock=fakes.FakeClock(0.0)))
    assert not any(ev.startswith("reprepro.") for ev in stuck_ev)


def test_prune_jenkins_builds_exports_before_delete_and_prune_all_snapshots() -> None:
    events: list[str] = []
    job = "Lbin_uR64__rcutils__ubuntu_resolute_amd64__binary"
    statuses = {1: "SUCCESS", 2: "RUNNING", 3: "FAILURE", 4: "SUCCESS", 5: "SUCCESS"}
    builds = tuple(core.BuildRecord(job, n, st, 25.0) for n, st in statuses.items())
    jenkins = fakes.FakeJenkinsAdapter(events=events, builds=builds)
    docker = fakes.FakeDockerAdapter(anonymous_volumes=3, events=events)
    store = fakes.FakeArtifactStore(events=events)
    mgr = StorageManager(jenkins, docker, fakes.FakeRepreproAdapter(events=events), store)

    ctx = core.DeadlineContext.from_timeout(10.0, clock=fakes.FakeClock())
    snap = mgr.prune_all(ctx, mode="warm-preserve", keep_last=2)
    assert snap.anonymous_volumes == 0 and snap.reprepro_integrity_ok is True
    assert sorted(jenkins.builds[job]) == [2, 4, 5]
    assert [row["build_number"] for row in store.read_jsonl(PRUNED_BUILDS_ARTIFACT)] == [1, 3]

    appends = [i for i, ev in enumerate(events) if ev.startswith("artifact_store.append_jsonl")]
    deletes = [i for i, ev in enumerate(events) if ev.startswith("jenkins.delete_build")]
    assert len(appends) == len(deletes) == 2
    assert all(a < d for a, d in zip(appends, deletes, strict=True))


def test_enforce_watermarks_normal_warning_and_critical_levels() -> None:
    ctx = core.DeadlineContext.from_timeout(30.0, clock=fakes.FakeClock())
    n_mgr, _, n_ev = _watermark_fixture(120 * core.GIB)
    assert n_mgr.enforce_watermarks(ctx).level == core.WatermarkLevel.NORMAL
    assert "reprepro.delete_unreferenced_and_clear_vanished" in n_ev

    w_mgr, _, w_ev = _watermark_fixture(75 * core.GIB)
    assert w_mgr.enforce_watermarks(ctx).level == core.WatermarkLevel.WARNING
    assert {"reprepro.prune_incoming_queue", "docker.prune_agent_docker:warm-preserve"} <= set(w_ev)

    job = "Lsrc_uR__rcl__ubuntu_resolute__source"
    c_builds = tuple(core.BuildRecord(job, n, "SUCCESS", 10.0) for n in range(1, 6))
    c_free = {
        adp.JENKINS_CONTAINER: 120 * core.GIB,
        adp.AGENT_CONTAINER: 30 * core.GIB,
        adp.REPO_CONTAINER: 90 * core.GIB,
    }
    c_mgr, c_j, c_ev = _watermark_fixture(c_free, c_builds)
    c_dec = c_mgr.enforce_watermarks(ctx)
    assert c_dec.level == core.WatermarkLevel.CRITICAL and c_dec.free_bytes == 30 * core.GIB
    assert c_j.quieting_down is True and sorted(c_j.builds[job]) == [3, 4, 5]
    assert {"docker.prune_agent_docker:cold-reset", "docker.garbage_collect_registry"} <= set(c_ev)
