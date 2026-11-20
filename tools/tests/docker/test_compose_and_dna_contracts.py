"""Contract tests for headless Docker Compose topology, Cinc DNA precedence, and lab.sh."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import yaml

from buildfarm_tools.adapters import docker_adapter as da

REPO_ROOT = Path(__file__).resolve().parents[3]
DOCKER_DIR = REPO_ROOT / "docker"
CINC_DIR = DOCKER_DIR / "cinc"


def test_compose_topology_zero_host_ports_and_control_plane_mounts() -> None:
    compose = yaml.safe_load((DOCKER_DIR / "compose.yaml").read_text(encoding="utf-8"))
    services = compose["services"]
    expected = {
        "jenkins": da.JENKINS_CONTAINER,
        "agent-amd64": da.AGENT_CONTAINER,
        "repo": da.REPO_CONTAINER,
        "registry": da.REGISTRY_CONTAINER,
        "tools": "rosbf-tools",
    }
    assert set(services) == set(expected)
    assert compose["networks"]["buildfarm_net"]["driver"] == "bridge"

    for svc_name, container_name in expected.items():
        svc = services[svc_name]
        assert "ports" not in svc and svc.get("network_mode") != "host"
        assert svc["container_name"] == container_name and svc["hostname"] == svc_name
        assert svc["networks"] == ["buildfarm_net"]

    for cinc_svc in ("jenkins", "agent-amd64", "repo"):
        svc = services[cinc_svc]
        assert svc["privileged"] is True and svc["cgroup"] == "host"
        vols = set(svc["volumes"])
        assert "../submodules/cookbook-ros-buildfarm:/etc/cinc/cookbooks/ros_buildfarm:ro" in vols
        assert "./cinc:/etc/cinc/local:ro" in vols
        assert "../artifacts/secrets/data_bags:/etc/cinc/data_bags:ro" in vols
        assert any(v.endswith(":/var/lib/docker") for v in vols)

    assert services["registry"]["environment"]["REGISTRY_STORAGE_DELETE_ENABLED"] == "true"
    tools_vols = set(services["tools"]["volumes"])
    assert "/var/run/docker.sock:/var/run/docker.sock" in tools_vols
    assert {"..:/workspace", "tools_home:/root"} <= tools_vols


def test_cinc_solo_and_dna_attribute_precedence_contracts() -> None:
    solo_rb = (CINC_DIR / "solo.rb").read_text(encoding="utf-8")
    assert 'cache_path "/var/cache/cinc"' in solo_rb
    assert 'chef_guid_path "/var/cache/cinc/cinc_guid"' in solo_rb
    assert 'cookbook_path ["/etc/cinc/cookbooks"]' in solo_rb
    assert 'data_bag_path "/etc/cinc/data_bags"' in solo_rb
    assert 'environment_path "/etc/cinc/local/environments"' in solo_rb
    assert 'name "test"' in (CINC_DIR / "environments/test.rb").read_text(encoding="utf-8")
    if ruby_bin := shutil.which("ruby"):
        for rb in (CINC_DIR / "solo.rb", CINC_DIR / "environments/test.rb"):
            assert subprocess.run([ruby_bin, "-c", str(rb)], check=False).returncode == 0

    dna_j = json.loads((CINC_DIR / "dna-jenkins.json").read_text(encoding="utf-8"))
    assert "agent" not in dna_j["ros_buildfarm"] and "jenkins_url" not in dna_j["ros_buildfarm"]
    assert dna_j["run_list"] == ["recipe[ros_buildfarm::jenkins]"]
    assert dna_j["jenkins"]["block_api_endpoints"] is False
    assert "ALLOW_LOCAL_CHECKOUT=true" in dna_j["jenkins"]["jenkins_java_opts"]
    assert dna_j["ros_buildfarm"]["jenkins"]["ghprb_manage_webhooks"] is False
    assert (
        dna_j["ros_buildfarm"]["jenkins"]["pipeline_shared_lib_remote"]
        == "git://repo/pipeline-library.git"
    )

    dna_r = json.loads((CINC_DIR / "dna-repo.json").read_text(encoding="utf-8"))
    assert "agent" not in dna_r["ros_buildfarm"]
    assert dna_r["ros_buildfarm"]["jenkins_url"] == "http://jenkins:8080"
    assert dna_r["ros_buildfarm"]["apt_repos"]["suites"] == ["resolute"]
    assert dna_r["ros_buildfarm"]["apt_repos"]["architectures"] == ["amd64", "source"]
    assert dna_r["ros_buildfarm"]["rpm_repos"] == {}
    assert dna_r["run_list"] == ["recipe[ros_buildfarm::repo]"]

    dna_a = json.loads((CINC_DIR / "dna-agent.json").read_text(encoding="utf-8"))
    assert dna_a["ros_buildfarm"]["jenkins_url"] == "http://jenkins:8080"
    assert dna_a["ros_buildfarm"]["agent"]["nodename"] == "agent-amd64"
    assert dna_a["ros_buildfarm"]["agent"]["executors"] == 2
    assert dna_a["ros_buildfarm"]["agent"]["labels"] == ["buildagent"]
    assert dna_a["ros_buildfarm"]["agent"]["docker_disk_cleanup_cron"] is False
    assert dna_a["docker"]["insecure_registries"] == ["registry:5000", "repo:5000"]
    assert dna_a["run_list"] == ["recipe[ros_buildfarm::agent]"]


def test_dockerfiles_and_lab_script_round2_advisories() -> None:
    systemd_df = (DOCKER_DIR / "Dockerfiles/systemd-cinc.Dockerfile").read_text(encoding="utf-8")
    assert "needrestart" in systemd_df and "/etc/cinc/cookbooks/jenkins" in systemd_df
    assert "/etc/modprobe.d" in systemd_df
    assert "git config --system --add safe.directory '*'" in systemd_df
    assert "omnitruck.cinc.sh/install.sh | bash -s -- -P cinc -v 19" in systemd_df
    assert "/etc/systemd/system/git-daemon.service" in systemd_df

    tools_df = (DOCKER_DIR / "Dockerfiles/tools.Dockerfile").read_text(encoding="utf-8")
    for required in ("docker.io", "gnupg", "openssh-client", "rsync", "setuptools>=65,<69"):
        assert required in tools_df

    lab_sh = REPO_ROOT / "scripts/lab.sh"
    assert os.access(lab_sh, os.X_OK)
    lab_text = lab_sh.read_text(encoding="utf-8")
    assert "mkdir -p artifacts/secrets/data_bags artifacts/metrics" in lab_text
    assert lab_text.index("chmod 700 artifacts/secrets") < lab_text.index("docker compose")
    assert subprocess.run(["bash", "-n", str(lab_sh)], check=False).returncode == 0
