"""Hermetic unit tests for dotenv_loader and RedactingFilter using synthetic tmp_path files."""

import logging
from pathlib import Path

import pytest

from buildfarm_tools.adapters import dotenv_loader
from buildfarm_tools.adapters.logging_redactor import RedactingFilter, install_redacting_filter


def test_load_env_file_and_redacting_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fake_default = tmp_path / "fallback.env"
    fake_default.write_text("FALLBACK_SECRET=fallback-tok-999\n", encoding="utf-8")
    monkeypatch.setattr(dotenv_loader, "DEFAULT_WORKSPACE_ENV", fake_default)
    monkeypatch.chdir(tmp_path)
    load = dotenv_loader.load_env_file

    env_path = tmp_path / "custom.env"
    env_path.write_text(
        '# Synthetic test credentials\nexport PROD_JENKINS_TOKEN="super-secret-tok-123"\n'
        "PROD_JENKINS_URL=https://build.ros2.org # inline comment\n"
        "LITERAL_VAL='keep#hash'\nTINY_KEY=abc\n",
        encoding="utf-8",
    )
    redactor = RedactingFilter()
    env: dict[str, str] = {"PROD_JENKINS_URL": "https://preset.org"}
    loaded = load(env_path, redactor=redactor, allow_workspace_fallback=False, environ=env)
    assert (loaded, env["PROD_JENKINS_TOKEN"]) == (env_path, "super-secret-tok-123")
    assert (env["PROD_JENKINS_URL"], env["LITERAL_VAL"]) == ("https://preset.org", "keep#hash")
    assert redactor.scrub("tok=super-secret-tok-123 tiny=abc") == "tok=[REDACTED] tiny=abc"

    load(env_path, redactor=redactor, override=True, allow_workspace_fallback=False, environ=env)
    assert env["PROD_JENKINS_URL"] == "https://build.ros2.org"
    with pytest.raises(FileNotFoundError):
        load(tmp_path / "missing.env", allow_workspace_fallback=False, environ={})
    assert load(allow_workspace_fallback=True, environ={"BUILDFARM_ENV_FILE": "/nope"}) is None

    fb_env: dict[str, str] = {}
    assert load(allow_workspace_fallback=False, environ=fb_env) is None
    assert load(allow_workspace_fallback=True, environ=fb_env) == fake_default
    assert fb_env["FALLBACK_SECRET"] == "fallback-tok-999"

    for s in ("tok-short", "tok-short-extended-999", "true", "FALSE", "null", "None"):
        redactor.register_secret(s)
    assert (
        redactor.scrub('{"ok": true, "bad": false, "x": null}')
        == '{"ok": true, "bad": false, "x": null}'
    )
    logger = logging.getLogger("buildfarm_tools.test_redactor")
    install_redacting_filter(logger, redactor)
    pem = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk=\n-----END OPENSSH PRIVATE KEY-----"
    pgp_priv = "-----BEGIN PGP PRIVATE KEY BLOCK-----\nsecbody\n-----END PGP PRIVATE KEY BLOCK-----"
    pgp_pub = "-----BEGIN PGP PUBLIC KEY BLOCK-----\npubbody\n-----END PGP PUBLIC KEY BLOCK-----"
    sample = f"https://u:s3cr3tPass@build.ros2.org/api http://jenkins:8080/job/x@2 api_token=inSec&a=1 {pem} {pgp_priv} {pgp_pub}"
    with caplog.at_level(logging.INFO, logger=logger.name):
        logger.info("Auth %s %s", "tok-short-extended-999", sample)
    msg = caplog.records[0].getMessage()
    for leaked in ("tok-short", "s3cr3tPass", "inSec", "b3BlbnNzaC", "secbody", "super-secret"):
        assert leaked not in msg
    assert "https://u:[REDACTED]@build.ros2.org/api" in msg and "http://jenkins:8080/job/x@2" in msg
    assert "api_token=[REDACTED]&a=1" in msg and "-----BEGIN PGP PUBLIC KEY BLOCK-----" in msg
