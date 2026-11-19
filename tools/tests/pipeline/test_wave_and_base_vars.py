"""Contract tests for rosReleaseWaveOrchestrator.groovy and rosPrepareBaseImages.groovy."""

import re
from pathlib import Path

from buildfarm_tools.core.models import OrchestrationMode

REPO_ROOT = Path(__file__).resolve().parents[3]
VARS_DIR = REPO_ROOT / "pipeline-library/vars"


def _mask_comments_and_strings(text: str) -> str:
    return re.sub(
        r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|//.*",
        lambda m: " " * len(m.group(0)),
        text,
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


def test_ros_release_wave_orchestrator_cps_safety_idempotency_and_zero_node() -> None:
    src = (VARS_DIR / "rosReleaseWaveOrchestrator.groovy").read_text("utf-8")
    _assert_balanced_groovy(src)
    stripped = _mask_comments_and_strings(src)

    assert "import org.ros.buildfarm.DockerCommandBuilder" in src
    assert "def call(Map cfg = [:])" in src
    assert f"'{OrchestrationMode.WAVE_ORCHESTRATOR.value}'" in src
    assert re.search(r"\bnode\s*[\(\{]", stripped) is None
    assert re.search(r"\bsh\s*\(", stripped) is None
    assert re.search(r"\.(each|collect|findAll)\s*[\(\{]", stripped) is None
    assert "synchronized" not in stripped
    assert "Matcher" not in src and "JsonSlurper" not in src

    for token in (
        "DockerCommandBuilder.validateDockerMode",
        "List<String> completedJobs = []",
        "for (int w = 0; w < binaryWaves.size(); w++)",
        "for (int i = 0; i < rawJobs.size(); i++)",
        "Map<String, Closure> branches = [:]",
        "branches[jobName] = createJobBranch(jobName, completedJobs)",
        "completedJobs.contains(jobName)",
        "completedJobs.add(jobName)",
        "parallel(branches)",
        "runParallelWave('SourceDeb Wave', sourceJobs, completedJobs)",
        'runParallelWave("BinaryDeb Wave ${w}", waveJobs, completedJobs)',
        "stage('Sync Packages to Testing')",
        "build(job: syncJobName, wait: true, propagate: true)",
        "completedJobs.add(syncJobName)",
    ):
        assert token in src


def test_ros_prepare_base_images_opt1_opt2_uid_network_and_prebaked_parity() -> None:
    src = (VARS_DIR / "rosPrepareBaseImages.groovy").read_text("utf-8")
    _assert_balanced_groovy(src)
    stripped = _mask_comments_and_strings(src)

    assert "def call(Map cfg = [:])" in src
    assert len(re.findall(r"\bsh\s*\(", stripped)) == 3
    assert re.search(r"\.(each|collect|findAll)\s*[\(\{]", stripped) is None
    assert "synchronized" not in stripped and "Matcher" not in src

    for line in src.splitlines():
        if "docker build " in line or "docker run " in line:
            assert "--network=host" in line, f"Missing --network=host in: {line}"

    for token in (
        "registry:5000/ros-buildfarm/task-generator-${distro}-${arch}:${osCodeName}",
        "registry:5000/ros-buildfarm/binarydeb-base-${distro}-${arch}:${osCodeName}",
        'baseImage.startsWith("${override}:")',
        "AGENT_UID=$(id -u)",
        r"--build-arg BUILDFARM_UID=\${AGENT_UID}",
        "BUILDKIT_INLINE_CACHE=1",
        "DOCKER_BUILDKIT=1 docker build --network=host",
        'userdel -r "${EXISTING_USER}"',
        'useradd -u "${BUILDFARM_UID}" -l -m buildfarm',
        "ros_buildfarm/ros_buildfarm/wrapper/apt.py",
        "ros_buildfarm/ros_buildfarm/wrapper/git.py",
        "COPY wrapper_scripts/ /tmp/wrapper_scripts/",
        "COPY keys/ /etc/apt/keyrings/",
        "COPY ros-buildfarm.list /etc/apt/sources.list.d/ros-buildfarm.list",
        "COPY ros-local-repo /etc/apt/preferences.d/ros-local-repo",
        'Pin: origin "repo"',
        "Pin-Priority: 600",
        "deb-src [${opt}]",
        "chmod -R a+rX /etc/apt/keyrings /etc/apt/sources.list.d /etc/apt/preferences.d /tmp/wrapper_scripts",
        "echo 'build --jobs=1' >> /etc/bazel.bazelrc",
        "devscripts dpkg-dev python3-apt python3-catkin-pkg-modules python3-empy python3-rosdistro-modules python3-yaml",
        "git python3-yaml dh-python ccache apt-src debhelper build-essential cmake",
        "'buildfarm'",
        "'root'",
        "docker push '${imageTag}'",
        "deleteDir()",
    ):
        assert token in src
