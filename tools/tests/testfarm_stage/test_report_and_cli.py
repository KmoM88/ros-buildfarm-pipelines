"""Hermetic tests for Option 1A Stage 1 report generator, CLI entrypoint, and safety guards."""

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeArtifactStore, FakeJenkinsAdapter

from buildfarm_tools.adapters import ControllerInventory, FilesystemArtifactStore
from buildfarm_tools.core import BuildRecord, SafetyViolationError
from testfarm_stage import adapters as ta
from testfarm_stage import core as tc
from testfarm_stage import orchestration as to
from testfarm_stage.cli import main as cli

REPO_ROOT = Path(__file__).resolve().parents[3]
NON_POC, CLEAN = "Rsrc_uR__ament_package__ubuntu_resolute__source", tc.CLEAN_SLICE_JOB_NAME


def test_wrapper_script_syntax_and_executable_bit() -> None:
    script = REPO_ROOT / "scripts/testfarm_stage.sh"
    assert script.is_file() and os.access(script, os.X_OK)
    subprocess.run(["bash", "-n", str(script)], check=True)
    txt = script.read_text("utf-8")
    assert "testfarm-stage" in txt and "artifacts/testfarm" in txt


def test_cli_subcommands_report_rendering_and_secret_scrubbing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty_md = to.generate_stage1_report(FakeArtifactStore())
    assert "_No `preflight.json` recorded._" in empty_md and "| _none_ |" in empty_md
    secret = "super-secret-stage1-tok-7788"
    env_file, out_dir, rep_path = tmp_path / ".env", tmp_path / "art", tmp_path / "out/report.md"
    lines = ('TEST_BUILDFARM_URL="https://build.test.ros2.org"', 'TEST_BUILDFARM_USER="u"')
    env_file.write_text("\n".join((*lines, f'TEST_BUILDFARM_TOKEN="{secret}"\n')), "utf-8")
    execs, plg = {"buildagent": 4, "building_repository": 1}, {"publish-over-ssh": "1.0"}
    inv = ControllerInventory("2.580.2", False, ("All", "Manage"), plg, execs, 5, 3, 3)

    def _on_invoke(job: str, _p: dict[str, Any] | None) -> int:
        n = (jk.jobs[job].last_build_number or 0) + 1
        jk.add_build(BuildRecord(job, n, "SUCCESS", 2.0))
        jk.set_job_state(job, last_build_number=n)
        return 1

    jk = FakeJenkinsAdapter(jobs=[NON_POC], inventory=inv, on_invoke=_on_invoke)
    vm, rdr = ta.FakeViewManager(views={"Manage": "<v/>"}), ta.FakeStageXmlRenderer()
    inj: dict[str, Any] = {"environ": {}, "adapter_cls": lambda *_a, **_k: jk}
    inj |= {"view_manager_cls": lambda *_a, **_k: vm, "renderer_cls": lambda *_a, **_k: rdr}
    base = ["--env-file", str(env_file), "--output-dir", str(out_dir)]

    assert cli.main([*base, "preflight"], **inj) == 0
    assert cli.main([*base, "preflight", "--require-pipeline-ready"], **inj) == 1
    no_jk = {**inj, "adapter_cls": lambda *_a, **_k: (_ for _ in ()).throw(AssertionError())}
    assert cli.main(["--output-dir", str(out_dir), "deploy", "--dry-run"], **no_jk) == 0
    assert (out_dir / f"rendered_xml/jobs/{CLEAN}.xml").is_file() and len(vm.views) == 1
    assert cli.main([*base, "deploy", "--topology", "poc_fs"], **inj) == 0
    assert (len(vm.views), len(jk.jobs)) == (4, 31)
    assert cli.main([*base, "clean-apt", "--poll-seconds", "0.01"], **inj) == 0
    assert jk.jobs[CLEAN].last_build_number == 1
    assert cli.main([*base, "teardown", "--topology", "poc_fs"], **inj) != 0
    assert len(vm.views) == 4 and CLEAN in jk.jobs
    assert cli.main([*base, "teardown", "--topology", "both", "--confirm"], **inj) == 0
    assert (set(jk.jobs), set(vm.views)) == ({NON_POC}, {"Manage"})

    fs_s, m_vals = FilesystemArtifactStore(out_dir), (5.0, 2.0, 8.0, 14.0, 3.0, 5.5)
    w_fs = tc.StageWaveSummary("s1", "poc_fs", 13, 13, 28, 2, 95.0, *m_vals)
    w_pp = tc.StageWaveSummary("s1", f"poc_pipe-{secret}", 13, 13, 26, 0, 80.0, *m_vals)
    js = ("j1", "j2", "j3")
    s2 = tc.RebootSurvivalResult("poc_pipe", "w3", js, 3, 3, 13, 18.0, True, 12.0, True)
    (fs_s.append_jsonl("s1_waves.jsonl", w_fs), fs_s.append_jsonl("s1_waves.jsonl", w_pp))
    fs_s.append_jsonl("s1_builds.jsonl", BuildRecord(CLEAN, 1, "SUCCESS", 2.0))
    fs_s.append_jsonl("s2_reboot_results.jsonl", s2)
    assert cli.main([*base, "report", "--report-path", str(rep_path)], **inj) == 0

    stdout, md = capsys.readouterr().out, rep_path.read_text("utf-8")
    pre_raw = (out_dir / "preflight.json").read_text("utf-8")
    art_md = (out_dir / "testfarm_stage1_metrics_report.md").read_text("utf-8")
    assert secret not in stdout and secret not in md and secret not in pre_raw
    assert "[REDACTED]" in md and art_md == md
    t1 = (*tc.EXPECTED_TESTFARM_VIEWS, "Lrel_poc_fs_trigger-jobs", CLEAN, "Testing Sync", "3/3")
    t2 = ("Lrel_poc_pipe_pipeline-trigger-wave", "Post-Cleanup Publish+Import (s)")
    assert "03-start-quiet Observed" in md and all(tok in md for tok in (*t1, *t2))


def test_prod_buildfarm_url_blocked_on_all_mutating_subcommands() -> None:
    u = "https://build.ros2.org"
    env = {"JENKINS_URL": u, "TEST_BUILDFARM_USER": "u", "TEST_BUILDFARM_TOKEN": "tok-1234"}
    c1 = ([c] for c in ("deploy", "run-s1", "monitor-s2", "clean-apt"))
    c2 = (["deploy", "--topology", "poc_fs"], ["teardown", "--confirm"])
    for sub_argv in (*c1, *c2, ["preflight", "--check-write-crumb"]):
        with pytest.raises(SafetyViolationError, match="strictly read-only"):
            cli.main(sub_argv, environ=dict(env))
