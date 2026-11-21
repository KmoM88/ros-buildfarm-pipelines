"""Headless Day-0/Day-1 local buildfarm bootstrap, config publishing, and job provisioning."""

import base64
import io
import os
import shlex
import subprocess
import sys
import tarfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import yaml

from buildfarm_tools import adapters as adp
from buildfarm_tools import core

type Ctx = core.DeadlineContext
type Secrets = adp.ProvisionedSecrets
type OptSecrets = Secrets | None
type JobGeneratorRunner = Callable[[Ctx, Sequence[str], Mapping[str, str]], None]

DEFAULT_LOCAL_JENKINS_URL: Final = "http://jenkins:8080"
DEFAULT_CONFIG_URL: Final = "http://repo/ros_buildfarm_config/index.yaml"
DEFAULT_ROS_BUILDFARM_URL: Final = "git://repo/ros_buildfarm.git"
DEFAULT_ROS_BUILDFARM_BRANCH: Final = "rossif/lyrical-pipelines-iter2"
PIPELINE_LIB_BARE_REPO: Final = "/var/repos/git/pipeline-library.git"
ROS_BUILDFARM_BARE_REPO: Final = "/var/repos/git/ros_buildfarm.git"
REPO_CONFIG_DIR: Final = "/var/repos/ros_buildfarm_config"
JENKINS_AGENT_INI_PATH: Final = "/home/jenkins-agent/.buildfarm/jenkins.ini"
GPG_KEY_PLACEHOLDER: Final = "__LOCAL_REPO_GPG_PUBLIC_KEY__"
GIT_DAEMON_CMD: Final = ("systemctl", "enable", "--now", "git-daemon.service")
_CINC_ARGS = ("/opt/cinc/bin/cinc-solo", "-c", "/etc/cinc/local/solo.rb", "-E", "test", "-j")


@dataclass(frozen=True)
class BootstrapOptions:
    pipeline_jobs: bool = False
    orchestration_mode: core.OrchestrationMode = core.OrchestrationMode.REVERSE_TRIGGER
    docker_mode: core.DockerMode = core.DockerMode.BASELINE
    docker_base_image_override: str | None = None
    prebaked_base_image: bool = False


_DEFAULT_OPTS: Final = BootstrapOptions()


def _replace_gpg(val: Any, key: str) -> Any:
    if val == GPG_KEY_PLACEHOLDER:
        return key
    if isinstance(val, Mapping):
        return {k: _replace_gpg(v, key) for k, v in val.items()}
    return [_replace_gpg(v, key) for v in val] if isinstance(val, list) else val


def _archive_dir_b64(src_dir: Path, entries: Mapping[str, bytes]) -> str:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for path in sorted(src_dir.rglob("*")) if src_dir.is_dir() else ():
            rel = path.relative_to(src_dir)
            if ".git" not in rel.parts and rel.as_posix() not in entries:
                tf.add(path, arcname=rel.as_posix(), recursive=False)
        for name, data in sorted(entries.items()):
            info = tarfile.TarInfo(name=name)
            info.size, info.mode = len(data), 0o644
            tf.addfile(info, io.BytesIO(data))
    return base64.b64encode(buf.getvalue()).decode("ascii")


def default_job_generator_runner(ctx: Ctx, cmd: Sequence[str], env: Mapping[str, str]) -> None:
    t, e = ctx.remaining_seconds(), dict(env)
    try:
        proc = subprocess.run(
            list(cmd), shell=False, check=False, capture_output=True, text=True, timeout=t, env=e
        )
    except subprocess.TimeoutExpired as exc:
        raise core.DeadlineExceededError(f"Timed out executing {cmd[0]}") from exc
    if proc.returncode != 0:
        raise core.CommandExecutionError(cmd, proc.returncode, proc.stderr, proc.stdout)


@dataclass
class BootstrapFlow:
    docker: adp.DockerPort
    secrets_provisioner: adp.SecretsPort
    workspace_root: Path
    jenkins: adp.JenkinsPort | None = None
    jenkins_factory: Callable[[str, str], adp.JenkinsPort] | None = None
    job_generator_runner: JobGeneratorRunner = default_job_generator_runner
    jenkins_url: str = DEFAULT_LOCAL_JENKINS_URL
    package_names: tuple[str, ...] = core.TIER_1A_PACKAGES
    poll_interval_seconds: float = 2.0

    def _exec_sh(self, ctx: Ctx, container: str, sh: str, text: str) -> None:
        self.docker.exec_command(ctx, container, ["sh", "-ceu", sh], input_text=text)

    def _validate_worktree_submodules(self) -> None:
        if not (self.workspace_root / ".git").exists():
            return
        for rel in (
            "submodules/ros_buildfarm/setup.py",
            "submodules/ros_buildfarm_config/index.yaml",
        ):
            target = self.workspace_root / rel
            if not target.is_file():
                raise FileNotFoundError(f"Missing worktree submodule file: {target}")

    def _render_and_validate_configs(
        self, secrets: adp.ProvisionedSecrets, opts: BootstrapOptions
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        cfg = self.workspace_root / "submodules/ros_buildfarm_config"
        raw_idx = yaml.safe_load((cfg / "index.yaml").read_text("utf-8"))
        raw_rel = yaml.safe_load((cfg / "lyrical/release-build.yaml").read_text("utf-8"))
        core.SafetyPolicy.validate_buildfarm_configs(raw_idx, raw_rel)
        idx_data: dict[str, Any] = _replace_gpg(raw_idx, secrets.gpg_public_key)
        rel_data: dict[str, Any] = _replace_gpg(raw_rel, secrets.gpg_public_key) | {
            "ros_buildfarm_repository_version": DEFAULT_ROS_BUILDFARM_BRANCH,
            "pipeline_jobs": bool(opts.pipeline_jobs),
            "orchestration_mode": opts.orchestration_mode.value,
            "docker_mode": opts.docker_mode.value,
            "prebaked_base_image": bool(opts.prebaked_base_image),
        }
        rel_data.pop("docker_base_image_override", None)
        if opts.docker_base_image_override is not None:
            rel_data["docker_base_image_override"] = opts.docker_base_image_override
        core.SafetyPolicy.validate_buildfarm_configs(idx_data, rel_data)
        return idx_data, rel_data

    def _seed_git_repos_and_daemon(self, ctx: Ctx) -> None:
        for rel_dir, branch, bare_dest in (
            ("pipeline-library", "main", PIPELINE_LIB_BARE_REPO),
            ("submodules/ros_buildfarm", DEFAULT_ROS_BUILDFARM_BRANCH, ROS_BUILDFARM_BARE_REPO),
        ):
            b64 = _archive_dir_b64(self.workspace_root / rel_dir, {".keep": b""})
            qb, qd = shlex.quote(branch), shlex.quote(bare_dest)
            sh = (
                'tmp=$(mktemp -d) && trap \'rm -rf "$tmp"\' EXIT && mkdir -p "$tmp/src" /var/repos/git'
                f' && base64 -d | tar -xf - -C "$tmp/src" && git -C "$tmp/src" init -q -b {qb}'
                ' && git -C "$tmp/src" add -A && git -C "$tmp/src" -c user.name=rosbf'
                " -c user.email=rosbf@local.invalid commit -q --allow-empty -m seed"
                f' && rm -rf {qd}.tmp && git clone -q --bare --branch {qb} "$tmp/src" {qd}.tmp'
                f" && git -C {qd}.tmp symbolic-ref HEAD refs/heads/{qb}"
                f" && rm -rf {qd} && mv {qd}.tmp {qd} && chmod -R a+rX /var/repos/git"
            )
            self._exec_sh(ctx, adp.REPO_CONTAINER, sh, b64)
        self.docker.exec_command(ctx, adp.REPO_CONTAINER, GIT_DAEMON_CMD)

    def _publish_rendered_configs(
        self, ctx: Ctx, idx_data: Mapping[str, Any], rel_data: Mapping[str, Any]
    ) -> None:
        files = (("index.yaml", idx_data), ("lyrical/release-build.yaml", rel_data))
        overrides = {k: yaml.safe_dump(dict(v), sort_keys=False).encode("utf-8") for k, v in files}
        b64 = _archive_dir_b64(self.workspace_root / "submodules/ros_buildfarm_config", overrides)
        d = REPO_CONFIG_DIR
        sh = (
            f"rm -rf {d}.tmp && mkdir -p {d}.tmp && base64 -d | tar -xf - -C {d}.tmp"
            f" && rm -rf {d} && mv {d}.tmp {d} && test -f {d}/index.yaml"
            f" && if id -u jenkins-agent >/dev/null 2>&1; then chown -R jenkins-agent:jenkins-agent {d}; fi"
            f" && chmod -R a+rX {d}"
        )
        self._exec_sh(ctx, adp.REPO_CONTAINER, sh, b64)

    def _run_cinc(self, ctx: Ctx, container: str, dna: str) -> None:
        cmd = [*_CINC_ARGS, f"/etc/cinc/local/{dna}"]
        self.docker.exec_command(ctx, container, cmd, env={"CHEF_LICENSE": "accept"})

    def publish_configs_and_git_repos(
        self, ctx: Ctx, secrets: adp.ProvisionedSecrets, options: BootstrapOptions = _DEFAULT_OPTS
    ) -> None:
        ctx.check()
        self._validate_worktree_submodules()
        idx_data, rel_data = self._render_and_validate_configs(secrets, options)
        self._seed_git_repos_and_daemon(ctx)
        self._publish_rendered_configs(ctx, idx_data, rel_data)

    def wait_online_and_lift_quiet_down(
        self, ctx: Ctx, *, cancel_quiet_down: bool = True, secrets: OptSecrets = None
    ) -> None:
        core.SafetyPolicy.validate_jenkins_url(self.jenkins_url, allow_mutation=True)
        if self.poll_interval_seconds <= 0:
            raise ValueError(f"poll_interval_seconds must be > 0, got {self.poll_interval_seconds}")
        if self.jenkins is None and self.jenkins_factory is not None and secrets is not None:
            self.jenkins = self.jenkins_factory(secrets.admin_username, secrets.admin_password)
        if (jenkins := self.jenkins) is None:
            raise ValueError("BootstrapFlow requires jenkins or jenkins_factory with secrets")
        while True:
            ctx.check()
            try:
                jenkins.list_job_names()
                if cancel_quiet_down:
                    jenkins.cancel_quiet_down()
                return
            except core.JenkinsOperationError:
                ctx.sleep(self.poll_interval_seconds)

    def generate_jobs(self, ctx: Ctx, options: BootstrapOptions = _DEFAULT_OPTS) -> None:
        _ = options
        ctx.check()
        rosbf = self.workspace_root / "submodules/ros_buildfarm"
        py = os.environ.get("PYTHONPATH", "")
        env = dict(os.environ, PYTHONPATH=f"{rosbf}:{py}" if py else str(rosbf))
        env["ROS_BUILDFARM_REPOSITORY_URL"] = DEFAULT_ROS_BUILDFARM_URL
        env["ROS_BUILDFARM_REPOSITORY_VERSION"] = DEFAULT_ROS_BUILDFARM_BRANCH
        args, s_dir = (DEFAULT_CONFIG_URL, "lyrical", "default"), rosbf / "scripts/release"
        maint = str(s_dir / "generate_release_maintenance_jobs.py")
        rel = str(s_dir / "generate_release_jobs.py")
        self.job_generator_runner(ctx, [sys.executable, maint, *args], env)
        pkg_args = (*args, "--package-names", *self.package_names)
        self.job_generator_runner(ctx, [sys.executable, rel, *pkg_args], env)

    def reconfigure_jobs(self, ctx: Ctx, options: BootstrapOptions = _DEFAULT_OPTS) -> None:
        core.SafetyPolicy.validate_jenkins_url(self.jenkins_url, allow_mutation=True)
        secrets = self.secrets_provisioner.provision(ctx, jenkins_url=self.jenkins_url)
        self.publish_configs_and_git_repos(ctx, secrets, options)
        self.generate_jobs(ctx, options)

    def bootstrap(self, ctx: Ctx, options: BootstrapOptions = _DEFAULT_OPTS) -> Secrets:
        core.SafetyPolicy.validate_jenkins_url(self.jenkins_url, allow_mutation=True)
        self._validate_worktree_submodules()
        secrets = self.secrets_provisioner.provision(ctx, jenkins_url=self.jenkins_url)
        idx_data, rel_data = self._render_and_validate_configs(secrets, options)
        self._seed_git_repos_and_daemon(ctx)
        self._run_cinc(ctx, adp.JENKINS_CONTAINER, "dna-jenkins.json")
        self.wait_online_and_lift_quiet_down(ctx, cancel_quiet_down=True, secrets=secrets)
        u, pw, f = secrets.admin_username, secrets.admin_password, JENKINS_AGENT_INI_PATH
        ini, d = adp.format_jenkins_ini(self.jenkins_url, u, pw), str(Path(f).parent)
        ini_sh = (
            f"umask 077 && mkdir -p {d} && cat > {f} && chmod 0700 {d} && chmod 0600 {f}"
            f" && chown -R jenkins-agent:jenkins-agent {d}"
        )
        self._exec_sh(ctx, adp.JENKINS_CONTAINER, ini_sh, ini)
        self._run_cinc(ctx, adp.REPO_CONTAINER, "dna-repo.json")
        self._publish_rendered_configs(ctx, idx_data, rel_data)
        self.docker.exec_command(ctx, adp.REPO_CONTAINER, GIT_DAEMON_CMD)
        self._run_cinc(ctx, adp.AGENT_CONTAINER, "dna-agent.json")
        ccache = ["ccache", "--max-size=5G"]
        self.docker.exec_command(ctx, adp.AGENT_CONTAINER, ccache, user="jenkins-agent")
        self.generate_jobs(ctx, options)
        return secrets
