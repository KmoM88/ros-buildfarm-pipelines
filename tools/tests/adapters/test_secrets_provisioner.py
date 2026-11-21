"""Hermetic unit tests for LocalSecretsProvisioner data-bag schemas, modes, and idempotency."""

import errno
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from configparser import ConfigParser
from pathlib import Path

import pytest

from buildfarm_tools.adapters.logging_redactor import RedactingFilter
from buildfarm_tools.adapters.secrets_provisioner import (
    ALL_DATA_BAGS,
    LocalSecretsProvisioner,
    format_jenkins_ini,
)
from buildfarm_tools.core.deadline import DeadlineContext
from buildfarm_tools.core.errors import DeadlineExceededError


def test_provision_all_ten_data_bags_modes_gpg_signing_and_idempotency(tmp_path: Path) -> None:
    secrets_dir, ini_path = tmp_path / "secrets", tmp_path / "home" / ".buildfarm" / "jenkins.ini"
    redactor, ctx = RedactingFilter(), DeadlineContext.from_timeout(60.0)
    provisioner = LocalSecretsProvisioner(secrets_dir, jenkins_ini_path=ini_path, redactor=redactor)
    first = provisioner.provision(ctx)
    bags = first.data_bags_dir
    rb = lambda s: json.loads((bags / f"ros_buildfarm_{s}.json").read_text("utf-8"))

    assert stat.S_IMODE(secrets_dir.stat().st_mode) == 0o700 and len(ALL_DATA_BAGS) == 10
    assert {p.name for p in bags.iterdir() if p.is_dir()} == set(ALL_DATA_BAGS)
    empty = ("password_credentials", "secret_text_credentials", "dkim_configuration")
    assert all(list((bags / f"ros_buildfarm_{b}").iterdir()) == [] for b in empty)
    json_files = list(bags.rglob("*.json"))
    assert len(json_files) == 9 and [p for p in secrets_dir.rglob(".*")] == []
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in (*json_files, ini_path))

    pub_ssh, cred = rb("publish_over_ssh_key/test"), rb("private_key_credentials/jenkins_agent")
    assert "ssh_key" not in pub_ssh and pub_ssh["id"] == "test"
    assert pub_ssh["private_key"].startswith("-----BEGIN OPENSSH PRIVATE KEY-----")
    assert pub_ssh["public_key"].startswith("ssh-ed25519 ")
    assert cred["id"] == "jenkins_agent" and cred["test"]["private_key"] == pub_ssh["private_key"]
    assert (cred["test"]["id"], cred["test"]["name"]) == ("jenkins-agent", "jenkins-agent")

    hosts, known = rb("host_keys/repo")["test"], rb("ssh_known_hosts/repo")["test"]
    assert set(hosts) == {"dsa", "ecdsa", "ed25519", "rsa"}
    assert set(hosts["dsa"]) == {"public", "private"}
    assert all(hosts[k]["private"] and hosts[k]["public"] for k in ("ecdsa", "ed25519", "rsa"))
    ed_body = hosts["ed25519"]["public"].strip().split()[1]
    assert known == {"host": "repo", "key": ed_body, "key_type": "ed25519"}
    assert re.fullmatch(r"[A-Za-z0-9+/=]+", known["key"])

    admin, chef = rb("jenkins_users/admin"), rb("jenkins_users/chef")
    anon, gpg = rb("jenkins_users/anonymous"), rb("repository_signing_keys/test")
    assert admin["password"] == first.admin_password and chef["chef_user"] is True
    assert anon["password"] is None and "Jenkins.READ" in anon["permissions"]
    assert redactor.scrub(f"{admin['password']} {chef['password']}") == "[REDACTED] [REDACTED]"
    assert re.fullmatch(r"[0-9A-F]{40}", first.gpg_fingerprint)
    assert gpg["fingerprint"] == first.gpg_fingerprint
    assert first.gpg_public_key.startswith("-----BEGIN PGP PUBLIC KEY BLOCK-----")
    assert gpg["private_key"].startswith("-----BEGIN PGP PRIVATE KEY BLOCK-----")
    assert rb("upload_keys/local")["test"]["name"] == "local.pub"

    vdir = Path(tempfile.mkdtemp(prefix="rosbf-gpg-t-"))
    try:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GPG_")}
        env["GNUPGHOME"], sk = str(vdir), gpg["private_key"]
        subprocess.run(["gpg", "--batch", "--import"], input=sk, text=True, env=env, check=True)
        cmd = ["gpg", "--batch", "--armor", "--detach-sign", "-u", first.gpg_fingerprint]
        sig = subprocess.run(cmd, input="R\n", text=True, env=env, check=True, capture_output=True)
        assert sig.stdout.startswith("-----BEGIN PGP SIGNATURE-----")
    finally:
        subprocess.run(["gpgconf", "--homedir", str(vdir), "--kill", "all"], check=False)
        shutil.rmtree(vdir, ignore_errors=True)

    ini_text, parser = ini_path.read_text(encoding="utf-8"), ConfigParser()
    parser.read_string(ini_text)
    assert "[DEFAULT]" in ini_text and "[http://jenkins:8080]" in ini_text
    assert parser["http://jenkins:8080"]["password"] == first.admin_password

    r2 = RedactingFilter()
    p2 = LocalSecretsProvisioner(secrets_dir, jenkins_ini_path=ini_path, redactor=r2)
    second, rotated = p2.provision(ctx), provisioner.provision(ctx, force=True)
    assert second.admin_password == first.admin_password != rotated.admin_password
    assert second.gpg_fingerprint == first.gpg_fingerprint != rotated.gpg_fingerprint
    assert r2.scrub(second.admin_password) == "[REDACTED]"

    with pytest.raises(ValueError):
        LocalSecretsProvisioner(tmp_path, admin_username="chef")
    with pytest.raises(ValueError):
        format_jenkins_ini("http://jenkins:8080", "admin", "bad\npw")
    with pytest.raises(DeadlineExceededError):
        LocalSecretsProvisioner(tmp_path / "s").provision(DeadlineContext(deadline_monotonic=-1.0))


def test_read_only_secrets_dir_writes_writable_jenkins_ini_and_registers_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets_dir = tmp_path / "ro_secrets"
    ctx = DeadlineContext.from_timeout(60.0)
    seed = LocalSecretsProvisioner(secrets_dir, jenkins_ini_path=tmp_path / "seed.ini").provision(
        ctx
    )
    chef_pw = json.loads(
        (secrets_dir / "data_bags/ros_buildfarm_jenkins_users/chef.json").read_text("utf-8")
    )["password"]
    orig_chmod, orig_access = Path.chmod, os.access

    def _ro_chmod(self: Path, mode: int, *, follow_symlinks: bool = True) -> None:
        if self == secrets_dir or secrets_dir in self.parents:
            raise OSError(errno.EROFS, "Read-only file system", str(self))
        orig_chmod(self, mode, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "chmod", _ro_chmod)
    monkeypatch.setattr(
        os, "access", lambda p, m: False if Path(p) == secrets_dir else orig_access(p, m)
    )
    writable_ini = tmp_path / "ephemeral_root/.buildfarm/jenkins.ini"
    red = RedactingFilter()
    loaded = LocalSecretsProvisioner(
        secrets_dir, jenkins_ini_path=writable_ini, redactor=red
    ).provision(ctx)
    assert loaded.admin_password == seed.admin_password and writable_ini.is_file()
    assert stat.S_IMODE(writable_ini.stat().st_mode) == 0o600
    assert seed.admin_password in writable_ini.read_text("utf-8")
    assert red.scrub(f"{seed.admin_password}:{chef_pw}") == "[REDACTED]:[REDACTED]"

    monkeypatch.setattr(os, "access", orig_access)
    red_ro_ini = RedactingFilter()
    ro_both = LocalSecretsProvisioner(secrets_dir, redactor=red_ro_ini).provision(ctx)
    assert ro_both.admin_password == seed.admin_password
    assert red_ro_ini.scrub(f"{seed.admin_password}:{chef_pw}") == "[REDACTED]:[REDACTED]"
