"""Contract and JCasC ERB tests for the testfarm cookbook-ros-buildfarm submodule."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
UPSTREAM_BASE_SHA = "dd6cd9f"
EXPECTED_DIFF_FILES = {
    "attributes/jenkins.rb",
    "attributes/plugins.rb",
    "recipes/jenkins.rb",
    "templates/jenkins/jenkins.yaml.erb",
}
EXPECTED_RUNTIME_PLUGINS = {
    "pipeline-build-step": "605.v00486e8f4b_3e",
    "pipeline-stage-step": "345.va_96187909426",
    "workflow-basic-steps": "1129.v60e3c7e6654d",
    "workflow-durable-task-step": "1479.v56e587f413a_7",
}
MODIFIED_RUBY_FILES = (
    "attributes/jenkins.rb",
    "attributes/plugins.rb",
    "recipes/jenkins.rb",
)
ERB_RENDER_SCRIPT = """
cookbook_dir = ARGV[0]
cred_override = ARGV[1]
default = {
  "ros_buildfarm" => { "jenkins" => {} },
  "jenkins" => { "master" => {} },
  "anubis" => {},
}
eval(File.read(File.join(cookbook_dir, "attributes/jenkins.rb")), binding, "attributes/jenkins.rb")
raise "unexpected jenkins version" unless default["jenkins"]["master"]["version"] == "2.580.2"
j = default["ros_buildfarm"]["jenkins"]
@scheme = "https"
@server_name = "build.test.ros2.org"
@admin_email = j["admin_email"]
@ghprb_shared_secret = nil
@ghprb_manage_webhooks = j["ghprb_manage_webhooks"]
@timestamper_all_pipelines = j["timestamper_all_pipelines"]
@pipeline_durability_hint = j["pipeline_durability_hint"]
@pipeline_shared_lib_remote = j["pipeline_shared_lib_remote"]
@pipeline_shared_lib_version = j["pipeline_shared_lib_version"]
@pipeline_shared_lib_path = j["pipeline_shared_lib_path"]
@pipeline_shared_lib_credentials_id =
  cred_override.empty? ? j["pipeline_shared_lib_credentials_id"] : cred_override
erb_src = File.read(File.join(cookbook_dir, "templates/jenkins/jenkins.yaml.erb"))
puts ERB.new(erb_src, trim_mode: "-").result(binding)
"""


def _cookbook_dir() -> Path:
    cookbook_dir = REPO_ROOT / "submodules/testfarm/cookbook-ros-buildfarm"
    if not (cookbook_dir / "metadata.rb").is_file():
        pytest.skip("testfarm/cookbook-ros-buildfarm submodule not populated in worktree")
    return cookbook_dir


def test_testfarm_cookbook_clean_upstream_ancestry_and_diff() -> None:
    cookbook_dir = _cookbook_dir()
    ancestry = subprocess.run(
        ["git", "-C", str(cookbook_dir), "merge-base", "--is-ancestor", UPSTREAM_BASE_SHA, "HEAD"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert ancestry.returncode == 0, ancestry.stderr

    diff_proc = subprocess.run(
        ["git", "-C", str(cookbook_dir), "diff", "--name-only", f"{UPSTREAM_BASE_SHA}..HEAD"],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    assert set(diff_proc.stdout.splitlines()) == EXPECTED_DIFF_FILES


def test_testfarm_cookbook_ruby_syntax_plugins_and_recipe_wiring() -> None:
    cookbook_dir = _cookbook_dir()
    ruby_bin = shutil.which("ruby")
    assert ruby_bin is not None, "ruby binary is required for cookbook syntax checks"
    for rel in MODIFIED_RUBY_FILES:
        proc = subprocess.run(
            [ruby_bin, "-c", str(cookbook_dir / rel)],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        assert proc.returncode == 0, proc.stderr

    plugins_text = (cookbook_dir / "attributes/plugins.rb").read_text(encoding="utf-8")
    pairs = dict(re.findall(r'^\s*"([^"]+)"\s*=>\s*"([^"]+)",', plugins_text, re.MULTILINE))
    assert list(pairs) == sorted(pairs)
    for name, version in EXPECTED_RUNTIME_PLUGINS.items():
        assert pairs.get(name) == version
    assert "pipeline-stage-view" not in pairs
    assert "pipeline-stage-view" not in plugins_text

    jenkins_attr = (cookbook_dir / "attributes/jenkins.rb").read_text(encoding="utf-8")
    assert "default['jenkins']['master']['version'] = '2.580.2'" in jenkins_attr

    jenkins_recipe = (cookbook_dir / "recipes/jenkins.rb").read_text(encoding="utf-8")
    for var_name in (
        "timestamper_all_pipelines:",
        "pipeline_durability_hint:",
        "pipeline_shared_lib_remote:",
        "pipeline_shared_lib_version:",
        "pipeline_shared_lib_path:",
        "pipeline_shared_lib_credentials_id:",
    ):
        assert var_name in jenkins_recipe


@pytest.mark.parametrize("credentials_id", [None, "gh-token"])
def test_testfarm_cookbook_jcasc_erb_renders_valid_yaml(credentials_id: str | None) -> None:
    cookbook_dir = _cookbook_dir()
    ruby_bin = shutil.which("ruby")
    assert ruby_bin is not None, "ruby binary is required for ERB rendering"
    proc = subprocess.run(
        [ruby_bin, "-rerb", "-e", ERB_RENDER_SCRIPT, str(cookbook_dir), credentials_id or ""],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr

    parsed = yaml.safe_load(proc.stdout)
    unclassified = parsed["unclassified"]
    assert unclassified["timestamper"]["allPipelines"] is True
    assert unclassified["globalDefaultFlowDurabilityLevel"] == {
        "durabilityHint": "SURVIVABLE_NONATOMIC"
    }
    libraries = unclassified["globalLibraries"]["libraries"]
    assert len(libraries) == 1
    lib = libraries[0]
    assert lib["name"] == "ros-buildfarm-pipelines"
    assert lib["defaultVersion"] == "main"
    assert lib["implicit"] is False
    assert lib["allowVersionOverride"] is True
    assert lib["includeInChangesets"] is False
    modern_scm = lib["retriever"]["modernSCM"]
    assert modern_scm["libraryPath"] == "pipeline-library"
    git_scm = modern_scm["scm"]["git"]
    assert git_scm["remote"] == "https://github.com/KmoM88/ros-buildfarm-pipelines.git"
    if credentials_id is None:
        assert "credentialsId" not in git_scm
    else:
        assert git_scm["credentialsId"] == credentials_id
