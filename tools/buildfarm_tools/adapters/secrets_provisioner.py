"""Ephemeral local buildfarm secrets and Chef data-bag provisioner adapter."""

import errno
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol, runtime_checkable

from buildfarm_tools.adapters.artifact_store import _atomic_write_text
from buildfarm_tools.adapters.logging_redactor import GLOBAL_REDACTOR, RedactingFilter
from buildfarm_tools.core.deadline import DeadlineContext
from buildfarm_tools.core.errors import CommandExecutionError, DeadlineExceededError

_BAGS = (
    *("publish_over_ssh_key", "private_key_credentials", "ssh_known_hosts", "jenkins_users"),
    *("host_keys", "repository_signing_keys", "upload_keys", "password_credentials"),
    *("secret_text_credentials", "dkim_configuration"),
)
ALL_DATA_BAGS: Final[tuple[str, ...]] = tuple(f"ros_buildfarm_{s}" for s in _BAGS)
_FINGERPRINT_RE = re.compile(r"^[0-9A-F]{40}$")
_BASE64_KEY_RE = re.compile(r"^[A-Za-z0-9+/=]+$")
_GPG_UID = "ROS Buildfarm Local Lab <buildfarm@local.invalid>"
_GPG_LOOPBACK = ("--batch", "--yes", "--pinentry-mode", "loopback", "--passphrase", "")
_ANON_PERMS = ["Jenkins.READ", "Job.DISCOVER", "Job.READ", "View.READ"]
_RO_ERRNOS: Final = (errno.EROFS, errno.EACCES, errno.EPERM)


@dataclass(frozen=True)
class ProvisionedSecrets:
    admin_username: str
    admin_password: str
    gpg_public_key: str
    gpg_fingerprint: str
    data_bags_dir: Path
    jenkins_ini_path: Path


@runtime_checkable
class SecretsPort(Protocol):
    def provision(
        self, ctx: DeadlineContext, *, jenkins_url: str = "http://jenkins:8080", force: bool = False
    ) -> ProvisionedSecrets: ...


def format_jenkins_ini(jenkins_url: str, username: str, password: str) -> str:
    for k, v in (("jenkins_url", jenkins_url), ("username", username), ("password", password)):
        if not v or "\n" in v or "\r" in v:
            raise ValueError(f"Invalid {k} for jenkins.ini")
    body = f"username = {username}\npassword = {password}\n"
    return f"[DEFAULT]\n{body}\n[{jenkins_url}]\n{body}"


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def _write_secret_file(target: Path, content: str) -> Path:
    _private_dir(target.parent)
    _atomic_write_text(target, content).chmod(0o600)
    return target


type StrPath = Path | str
type StrEnv = Mapping[str, str] | None


def _run_cmd(
    cmd: Sequence[str], ctx: DeadlineContext, env: StrEnv = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    e, t = (dict(env) if env is not None else None), ctx.remaining_seconds()
    try:
        proc = subprocess.run(
            list(cmd), shell=False, check=False, capture_output=True, text=True, timeout=t, env=e
        )
    except subprocess.TimeoutExpired as exc:
        raise DeadlineExceededError(f"Timed out executing {cmd[0]}") from exc
    if check and proc.returncode != 0:
        raise CommandExecutionError(cmd, proc.returncode, proc.stderr, proc.stdout)
    return proc


def _ssh_keypair(
    ctx: DeadlineContext, workdir: Path, name: str, kt: str, comment: str, optional: bool = False
) -> dict[str, str]:
    kp = workdir / name
    cmd = ["ssh-keygen", "-q", "-t", kt, "-N", "", "-C", comment, "-f", str(kp)]
    if _run_cmd(cmd, ctx, check=not optional).returncode != 0:
        return {"public": "", "private": ""}
    return {"public": Path(f"{kp}.pub").read_text("utf-8"), "private": kp.read_text("utf-8")}


def _generate_gpg_signing_key(ctx: DeadlineContext) -> tuple[str, str, str]:
    gnupg_home = _private_dir(Path(tempfile.mkdtemp(prefix="rosbf-gpg-")))
    env = {k: v for k, v in os.environ.items() if not k.startswith("GPG_")}
    env["GNUPGHOME"] = str(gnupg_home)
    try:
        gen = ["gpg", *_GPG_LOOPBACK, "--quick-generate-key", _GPG_UID, "rsa3072", "sign", "never"]
        _run_cmd(gen, ctx, env)
        colons = _run_cmd(["gpg", "--batch", "--list-keys", "--with-colons"], ctx, env).stdout
        fpr_lines = (s.split(":")[9] for s in colons.splitlines() if s.startswith("fpr:"))
        fpr = next((f for f in fpr_lines if _FINGERPRINT_RE.match(f)), "")
        if not fpr:
            raise CommandExecutionError(["gpg", "--list-keys"], 1, "Missing 40-hex GPG fingerprint")
        pub = _run_cmd(["gpg", "--batch", "--armor", "--export", fpr], ctx, env).stdout
        sec_cmd = ["gpg", *_GPG_LOOPBACK, "--armor", "--export-secret-keys", fpr]
        return pub, _run_cmd(sec_cmd, ctx, env).stdout, fpr
    finally:
        t = max(0.5, min(5.0, ctx.deadline_monotonic - ctx.clock.monotonic()))
        kill_cmd = ["gpgconf", "--homedir", str(gnupg_home), "--kill", "all"]
        subprocess.run(kill_cmd, shell=False, check=False, capture_output=True, timeout=t)
        shutil.rmtree(gnupg_home, ignore_errors=True)


def _user_doc(u: str, pw: str | None, p: list[str], **kw: Any) -> dict[str, Any]:
    return {"id": u, "username": u, "password": pw, "public_keys": [], "permissions": p, **kw}


class LocalSecretsProvisioner:
    def __init__(
        self,
        secrets_dir: StrPath,
        *,
        jenkins_ini_path: StrPath | None = None,
        chef_environment: str = "test",
        admin_username: str = "admin",
        redactor: RedactingFilter | None = GLOBAL_REDACTOR,
    ) -> None:
        if not admin_username or admin_username in {"chef", "anonymous"}:
            raise ValueError(f"Invalid admin_username: {admin_username!r}")
        self.secrets_dir, self.data_bags_dir = Path(secrets_dir), Path(secrets_dir) / "data_bags"
        self.jenkins_ini_path = Path(jenkins_ini_path or self.secrets_dir / "jenkins.ini")
        self.chef_environment, self.admin_username = chef_environment, admin_username
        self._redactor = redactor

    def _finalize(self, url: str, pw: str, chef_pw: str, pub: str, fpr: str) -> ProvisionedSecrets:
        if not self.secrets_dir.exists() or os.access(self.secrets_dir, os.W_OK):
            try:
                for d in (
                    self.secrets_dir,
                    self.data_bags_dir,
                    *(self.data_bags_dir / b for b in ALL_DATA_BAGS),
                ):
                    _private_dir(d)
            except OSError as err:
                if err.errno not in _RO_ERRNOS:
                    raise
        ini = format_jenkins_ini(url, self.admin_username, pw)
        try:
            _write_secret_file(self.jenkins_ini_path, ini)
        except OSError as err:
            if err.errno not in _RO_ERRNOS:
                raise
        if self._redactor is not None:
            self._redactor.register_secret(pw)
            self._redactor.register_secret(chef_pw)
        return ProvisionedSecrets(
            self.admin_username, pw, pub, fpr, self.data_bags_dir, self.jenkins_ini_path
        )

    def provision(
        self, ctx: DeadlineContext, *, jenkins_url: str = "http://jenkins:8080", force: bool = False
    ) -> ProvisionedSecrets:
        ctx.check()
        if not force and (existing := self._try_load_existing(jenkins_url)) is not None:
            return existing

        env, u = self.chef_environment, self.admin_username
        admin_pw, chef_pw = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        ssh_tmp = _private_dir(Path(tempfile.mkdtemp(prefix="rosbf-ssh-")))
        try:
            agent_ssh = _ssh_keypair(ctx, ssh_tmp, "agent", "ed25519", "jenkins-agent@local")
            upload_ssh = _ssh_keypair(ctx, ssh_tmp, "upload", "ed25519", "upload@local")
            host_keys = {
                kt: _ssh_keypair(ctx, ssh_tmp, f"host_{kt}", kt, "root@repo", kt == "dsa")
                for kt in ("dsa", "ecdsa", "ed25519", "rsa")
            }
        finally:
            shutil.rmtree(ssh_tmp, ignore_errors=True)

        ed_parts = host_keys["ed25519"]["public"].strip().split()
        if len(ed_parts) < 2 or not _BASE64_KEY_RE.match(ed_parts[1]):
            raise ValueError("Unexpected ssh-keygen ed25519 public key format")
        gpg_pub, gpg_sec, gpg_fpr = _generate_gpg_signing_key(ctx)

        ssh_priv, ssh_pub = agent_ssh["private"], agent_ssh["public"]
        cred = {"id": "jenkins-agent", "name": "jenkins-agent", "username": "jenkins-agent"}
        cred |= {"description": "Repo SSH key", "private_key": ssh_priv}
        known = {"host": "repo", "key": ed_parts[1], "key_type": "ed25519"}
        upload = {"id": "local", "name": "local.pub", "content": upload_ssh["public"]}
        gpg_doc = {"id": env, "public_key": gpg_pub, "private_key": gpg_sec, "fingerprint": gpg_fpr}
        chef_doc = _user_doc("chef", chef_pw, ["Jenkins.ADMINISTER"], chef_user=True)
        ssh_doc = {"id": env, "private_key": ssh_priv, "public_key": ssh_pub}
        items: dict[str, Mapping[str, Any]] = {
            f"jenkins_users/{u}": _user_doc(u, admin_pw, ["Jenkins.ADMINISTER"]),
            "jenkins_users/chef": chef_doc,
            "jenkins_users/anonymous": _user_doc("anonymous", None, _ANON_PERMS),
            f"publish_over_ssh_key/{env}": ssh_doc,
            "private_key_credentials/jenkins_agent": {"id": "jenkins_agent", env: cred},
            "ssh_known_hosts/repo": {"id": "repo", env: known},
            "host_keys/repo": {"id": "repo", env: host_keys},
            f"repository_signing_keys/{env}": gpg_doc,
            "upload_keys/local": {"id": "local", env: upload},
        }
        for rel, doc in items.items():
            path = self.data_bags_dir / f"ros_buildfarm_{rel}.json"
            _write_secret_file(path, f"{json.dumps(doc, indent=2, sort_keys=True)}\n")
        return self._finalize(jenkins_url, admin_pw, chef_pw, gpg_pub, gpg_fpr)

    def _read_bag(self, suffix: str) -> dict[str, Any]:
        path = self.data_bags_dir / f"ros_buildfarm_{suffix}.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def _try_load_existing(self, jenkins_url: str) -> ProvisionedSecrets | None:
        bag_ok = all((self.data_bags_dir / b).is_dir() for b in ALL_DATA_BAGS)
        if not self.secrets_dir.is_dir() or not bag_ok:
            return None
        env, rb = self.chef_environment, self._read_bag
        try:
            admin, chef = rb(f"jenkins_users/{self.admin_username}"), rb("jenkins_users/chef")
            rb("jenkins_users/anonymous")
            pub_ssh, gpg = rb(f"publish_over_ssh_key/{env}"), rb(f"repository_signing_keys/{env}")
            cred_e = rb("private_key_credentials/jenkins_agent")[env]
            known_e, hosts_e = rb("ssh_known_hosts/repo")[env], rb("host_keys/repo")[env]
            upload_e = rb("upload_keys/local")[env]
            admin_pw, chef_pw = admin["password"], chef["password"]
            gpg_pub, gpg_sec, gpg_fpr = gpg["public_key"], gpg["private_key"], gpg["fingerprint"]
            strs = (admin_pw, chef_pw, gpg_pub, gpg_sec, gpg_fpr)
            str_ok = all(isinstance(s, str) and bool(s) for s in strs)
            gpg_ok = gpg_pub.startswith("-----BEGIN PGP PUBLIC KEY BLOCK-----")
            sec_ok = gpg_sec.startswith("-----BEGIN PGP PRIVATE KEY BLOCK-----")
            ssh_ok = bool(
                pub_ssh["private_key"] and pub_ssh["public_key"] and cred_e["private_key"]
            )
            ids_ok = cred_e["id"] == cred_e["name"] == "jenkins-agent" and known_e["host"] == "repo"
            host_ok = set(hosts_e) >= {"dsa", "ecdsa", "ed25519", "rsa"} and bool(
                upload_e["content"]
            )
            key_ok = bool(_FINGERPRINT_RE.match(gpg_fpr) and _BASE64_KEY_RE.match(known_e["key"]))
            if not (str_ok and gpg_ok and sec_ok and ssh_ok and ids_ok and host_ok and key_ok):
                return None
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return self._finalize(jenkins_url, admin_pw, chef_pw, gpg_pub, gpg_fpr)
