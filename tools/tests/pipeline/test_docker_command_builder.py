"""Contract tests for UpstreamVerifier.groovy and DockerCommandBuilder.groovy."""

import re
from pathlib import Path

from buildfarm_tools.core.models import DockerMode

REPO_ROOT = Path(__file__).resolve().parents[3]
SRC_DIR = REPO_ROOT / "pipeline-library/src/org/ros/buildfarm"
ALL_DOCKER_MODES = (
    "baseline",
    "shared-generator",
    "shared-generator-and-base",
    "buildkit-apt-cache",
    "ephemeral-run",
    "ament-base",
)
EXPECTED_TOKENS = (
    (r"subprocess_reaper.py\" \$\$ --cid-file", r"-v \"\$WORKSPACE/keys:/tmp/keys:ro\"")
    + ("exec runuser -u buildfarm -- sh -c", "Pin-Priority: 600", "deb-src [", "*.deb", "*.ddeb")
    + ("${HOME:-/home/jenkins-agent}/.ccache", "/home/buildfarm/.ccache", "*.dsc", "*.changes")
    + ("StrictHostKeyChecking=accept-new", "rsync -av --chmod=F644,D755", "*.debian.tar.*")
    + ("/var/repos/ubuntu/building/queue/", "run_sourcedeb_job.py", "run_binarydeb_job.py")
    + ("get_sourcedeb.py", "append_build_timestamp.py", "create_binarydeb_task_generator.py")
    + ("BUILDKIT_INLINE_CACHE=1", "--cache-from=", "--docker-base-image-override", "*.orig.tar.*")
    + ("--prebaked-base-image", "--buildkit-apt-cache", "private static boolean isPrebakedBaseMode")
    + ("private static String shellQuote", "^[A-Za-z_][A-Za-z0-9_]*=", "IllegalArgumentException")
    + ("${HOME:-/home/jenkins-agent}/.cache/ros-buildfarm-apt/", "-${cfg.arch}/archives")
    + ("ephemeral_entrypoint.sh", 'chmod +x "$WORKSPACE/docker_build_binarydeb/')
    + (r'docker pull \"${checkImage}\"', r'docker pull \"${compileImage}\"')
    + (r'-e BUILDFARM_UID=\"\${AGENT_UID}\"', "-e DEBIAN_FRONTEND=noninteractive")
    + (r'-v \"\$WORKSPACE/docker_build_binarydeb:/tmp/docker_build_binarydeb:ro\"',)
    + (r'-v \"${aptCacheDir}:/var/cache/apt/archives\"', "mkdir -p /var/cache/apt/archives/partial")
    + ("*[!0-9]*", 'usermod -u "${BUILDFARM_UID}" buildfarm')
    + ('chown -R "${BUILDFARM_UID}" /home/buildfarm', "rm -f /etc/apt/apt.conf.d/docker-clean")
    + ("/etc/apt/apt.conf.d/keep-cache", "flock --timeout 600 /var/cache/apt/archives/.rosbf-")
    + ("xargs -r -d", "/tmp/docker_build_binarydeb/build_depends.txt")
    + ("apt.py update-install -q -y -o Debug::pkgProblemResolver=yes",)
    + ("runuser -u buildfarm -- env HOME=/home/buildfarm USER=buildfarm LOGNAME=buildfarm",)
    + ("build_binarydeb.py",)
)


def _assert_balanced_groovy(text: str) -> None:
    stripped = re.sub(r"//.*", "", text)
    stripped = re.sub(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"", '""', stripped)
    pairs = {"}": "{", ")": "(", "]": "["}
    stack: list[str] = []
    for ch in stripped:
        if ch in "{([":
            stack.append(ch)
        elif ch in pairs:
            assert stack and stack.pop() == pairs[ch]
    assert not stack


def test_upstream_verifier_non_cps_and_serializable_contracts() -> None:
    verifier = (SRC_DIR / "UpstreamVerifier.groovy").read_text("utf-8")
    _assert_balanced_groovy(verifier)
    assert "class UpstreamVerifier implements Serializable" in verifier
    assert "static String verifyRecursiveUpstreams(" in verifier
    assert verifier.count("@NonCPS") == 4
    assert "AbstractProject" in verifier and "ReverseBuildTrigger.class" in verifier
    assert "Items.fromNameList(" in verifier and "Result.FAILURE" in verifier
    assert "# BEGIN SECTION: Check upstream projects" in verifier
    assert "Matcher" not in verifier and "JsonSlurper " not in verifier


def test_docker_command_builder_modes_host_network_and_rsync_contracts() -> None:
    builder = (SRC_DIR / "DockerCommandBuilder.groovy").read_text("utf-8")
    _assert_balanced_groovy(builder)
    assert "class DockerCommandBuilder implements Serializable" in builder
    assert 'VOLUME ["/var/cache/apt/archives"]' not in builder
    assert "Matcher" not in builder and "synchronized" not in builder
    assert re.search(r"\.(each|collect|findAll)\s*[\(\{]", builder) is None
    for mode in DockerMode:
        assert f"'{mode.value}'" in builder
    for mode in ALL_DOCKER_MODES:
        assert f"'{mode}'" in builder
    for line in builder.splitlines():
        if "docker build " in line or "docker run " in line:
            assert "--network=host" in line, f"Missing --network=host in: {line}"
    for token in EXPECTED_TOKENS:
        assert token in builder, f"Missing token: {token}"
    ep_start = builder.index("ROSBF_EPHEMERAL_EOF")
    ep_end = builder.index("ROSBF_EPHEMERAL_EOF", ep_start + 1)
    ep_block = builder[ep_start:ep_end]
    assert ep_block.index("section('install binarydeb build-depends'") < ep_block.index(
        "section('Run Dockerfile - build binarydeb'"
    )
