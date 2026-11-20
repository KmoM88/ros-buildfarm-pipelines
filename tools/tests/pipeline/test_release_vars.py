"""Contract tests for Option A release entrypoints in pipeline-library/vars/."""

import re
from pathlib import Path

from buildfarm_tools.core.models import OrchestrationMode

REPO_ROOT = Path(__file__).resolve().parents[3]
VARS_DIR = REPO_ROOT / "pipeline-library/vars"


def _mask_comments_and_strings(text: str) -> str:
    no_comments = re.sub(r"//.*", lambda m: " " * len(m.group(0)), text)
    return re.sub(
        r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"",
        lambda m: " " * len(m.group(0)),
        no_comments,
    )


def _assert_balanced_groovy(text: str) -> None:
    stripped = _mask_comments_and_strings(text)
    pairs = {"}": "{", ")": "(", "]": "["}
    stack: list[str] = []
    for ch in stripped:
        if ch in "{([":
            stack.append(ch)
        elif ch in pairs:
            assert stack and stack.pop() == pairs[ch]
    assert not stack


def _extract_brace_block(text: str, marker: str) -> tuple[str, str, str]:
    idx = text.index(marker)
    brace_start = text.index("{", idx)
    stripped = _mask_comments_and_strings(text)
    depth = 0
    for pos in range(brace_start, len(stripped)):
        if stripped[pos] == "{":
            depth += 1
        elif stripped[pos] == "}":
            depth -= 1
            if depth == 0:
                return text[:idx], text[brace_start + 1 : pos], text[pos + 1 :]
    raise AssertionError(f"Unclosed block for {marker}")


def test_ros_release_sourcedeb_durable_sh_budget_upload_and_executor_release() -> None:
    src = (VARS_DIR / "rosReleaseSourceDeb.groovy").read_text("utf-8")
    _assert_balanced_groovy(src)
    assert "import org.ros.buildfarm.DockerCommandBuilder" in src
    assert "def call(Map cfg = [:])" in src
    assert len(re.findall(r"\bsh\s*\(", src)) <= 3
    assert "sshPublisher" not in src and "Matcher" not in src
    pre_node, node_body, post_node = _extract_brace_block(src, "node(nodeLabel)")
    assert "for (int nodeAttempt = 0; nodeAttempt < 2; nodeAttempt++)" in pre_node
    for token in (
        "enteredNode = true",
        "DockerCommandBuilder.buildPrepareWorkspaceScript(cfg, false)",
        "DockerCommandBuilder.buildSourceDebScript(cfg, skipCleanup)",
        "DockerCommandBuilder.buildRsyncUploadScript(cfg, remoteSubdir, 'sourcedeb')",
        "cfg.gitSshCredentialId",
        "retry(3)",
        "sshagent(credentials:",
        "currentBuild.description = pkgVersion",
        "deleteDir()",
    ):
        assert token in node_body
    assert "build(" not in node_body
    for token in (
        "stage('Import Package')",
        "job: cfg.importPackageJobName as String",
        "name: 'subfolder'",
        "name: 'debian_package_name'",
        "quietPeriod: 0",
        "wait: true",
        "propagate: true",
    ):
        assert token in post_node


def test_ros_release_binarydeb_upstream_gate_sh_budget_and_sync_gating() -> None:
    bin_groovy = (VARS_DIR / "rosReleaseBinaryDeb.groovy").read_text("utf-8")
    _assert_balanced_groovy(bin_groovy)
    assert "import org.ros.buildfarm.DockerCommandBuilder" in bin_groovy
    assert "import org.ros.buildfarm.UpstreamVerifier" in bin_groovy
    assert len(re.findall(r"\bsh\s*\(", bin_groovy)) <= 4
    assert "sshPublisher" not in bin_groovy and "Matcher" not in bin_groovy
    for mode in OrchestrationMode:
        assert f"'{mode.value}'" in bin_groovy

    pre_node, node_body, post_node = _extract_brace_block(bin_groovy, "node(nodeLabel)")
    assert "for (int nodeAttempt = 0; nodeAttempt < 2; nodeAttempt++)" in pre_node
    assert "UpstreamVerifier.verifyRecursiveUpstreams(currentBuild)" in pre_node
    assert "currentBuild.result = 'ABORTED'" in pre_node
    _, verify_stage, after_verify_stage = _extract_brace_block(
        pre_node, "stage('Verify Upstreams')"
    )
    assert "return" not in verify_stage
    assert "if (upstreamAborted)" in after_verify_stage and "return" in after_verify_stage

    for token in (
        "enteredNode = true",
        "DockerCommandBuilder.buildPrepareWorkspaceScript(cfg, true)",
        "DockerCommandBuilder.buildBinaryTaskGenScript(cfg)",
        "DockerCommandBuilder.buildBinaryCompileScript(cfg, skipCleanup)",
        "DockerCommandBuilder.buildRsyncUploadScript(cfg, remoteSubdir, 'binarydeb')",
        "retry(3)",
        "sshagent(credentials:",
        "currentBuild.description = pkgVersion",
        "deleteDir()",
    ):
        assert token in node_body
    assert "build(" not in node_body
    for token in (
        "stage('Import Package')",
        "quietPeriod: 0",
        "wait: true",
        "propagate: true",
        "cfg.triggerSyncOnComplete != false",
        "for (int i = 0; i < childProjects.size(); i++)",
        "wait: false, propagate: false",
    ):
        assert token in post_node
