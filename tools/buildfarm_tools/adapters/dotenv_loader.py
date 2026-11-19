"""Stdlib-only .env loader with automatic secret registration into RedactingFilter."""

import os
import re
from collections.abc import MutableMapping
from pathlib import Path

from buildfarm_tools.adapters.logging_redactor import GLOBAL_REDACTOR, RedactingFilter

DEFAULT_WORKSPACE_ENV = Path(
    "/usr/local/google/home/rossif/github/kmom88/ros-buildfarm-pipelines/.env"
)
_SECRET_KEY_RE = re.compile(r"(?i)(TOKEN|PASSWORD|SECRET|KEY|CREDENTIAL)")
_INLINE_COMMENT_RE = re.compile(r"\s+#")


def _resolve_candidate_env(
    env_file: Path | str | None, env_map: MutableMapping[str, str], allow_fallback: bool
) -> Path | None:
    if env_file is not None:
        if not (candidate := Path(env_file)).is_file():
            raise FileNotFoundError(f"Environment file not found: {candidate}")
        return candidate
    if env_from_var := env_map.get("BUILDFARM_ENV_FILE"):
        return c if (c := Path(env_from_var)).is_file() else None
    if (cwd_env := Path.cwd() / ".env").is_file():
        return cwd_env
    return DEFAULT_WORKSPACE_ENV if allow_fallback and DEFAULT_WORKSPACE_ENV.is_file() else None


def _parse_value(raw_val: str) -> str:
    val = raw_val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
        s = val[1:-1]
        return s.replace('\\"', '"').replace("\\n", "\n") if val[0] == '"' else s
    return _INLINE_COMMENT_RE.split(val, maxsplit=1)[0].strip()


def load_env_file(
    env_file: Path | str | None = None,
    *,
    redactor: RedactingFilter | None = None,
    override: bool = False,
    allow_workspace_fallback: bool = True,
    environ: MutableMapping[str, str] | None = None,
) -> Path | None:
    target_env: MutableMapping[str, str] = os.environ if environ is None else environ
    active_redactor = redactor if redactor is not None else GLOBAL_REDACTOR
    if (resolved := _resolve_candidate_env(env_file, target_env, allow_workspace_fallback)) is None:
        return None
    for raw_line in resolved.read_text(encoding="utf-8").splitlines():
        s = raw_line.strip()
        if not s or s.startswith("#"):
            continue
        s = s[6:].lstrip() if s.startswith(("export ", "export\t")) else s
        if "=" not in s or not (key := s.split("=", 1)[0].strip()):
            continue
        value = _parse_value(s.split("=", 1)[1])
        target_env[key] = value if override else target_env.setdefault(key, value)
        if _SECRET_KEY_RE.search(key):
            for secret in (value, target_env[key]):
                if len(secret.strip()) >= 4:
                    active_redactor.register_secret(secret)
    return resolved
