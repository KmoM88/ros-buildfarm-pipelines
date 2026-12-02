"""Logging filter and text redactor scrubbing credentials, tokens, and private keys."""

import logging
import re

_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?"
    r"-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
)
_BASIC_AUTH_URL_RE = re.compile(r"(https?://[^:@/\s\"']+:)(?!\[REDACTED\]@)[^@/\s\"']+(@)")
_KV_SECRET_RE = re.compile(
    r"(?i)\b([a-z0-9_]*(?:token|password|secret)[a-z0-9_]*=)(?:'[^'\\]*'|\"[^\"\\]*\"|[^\s'\"\\&,;]+)"
)
_NON_SECRET_LITERALS = frozenset({"true", "false", "null", "none", "yes", "no"})


class RedactingFilter(logging.Filter):
    def __init__(self, name: str = "") -> None:
        super().__init__(name)
        self._secrets: list[str] = []

    def register_secret(self, secret: str) -> None:
        cleaned = secret.strip()
        if (
            len(cleaned) >= 4
            and cleaned.lower() not in _NON_SECRET_LITERALS
            and cleaned != "[REDACTED]"
            and cleaned not in self._secrets
        ):
            self._secrets = sorted((*self._secrets, cleaned), key=len, reverse=True)

    def scrub(self, text: str) -> str:
        if not text:
            return text
        scrubbed = _PRIVATE_KEY_BLOCK_RE.sub("[REDACTED]", text)
        for secret in self._secrets:
            if secret in scrubbed:
                scrubbed = scrubbed.replace(secret, "[REDACTED]")
        scrubbed = _BASIC_AUTH_URL_RE.sub(r"\1[REDACTED]\2", scrubbed)
        return _KV_SECRET_RE.sub(r"\1[REDACTED]", scrubbed)

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg, record.args = self.scrub(record.getMessage()), ()
        if record.exc_text:
            record.exc_text = self.scrub(record.exc_text)
        return True


GLOBAL_REDACTOR = RedactingFilter()


def install_redacting_filter(
    logger: logging.Logger | None = None, redactor: RedactingFilter | None = None
) -> RedactingFilter:
    target = logger if logger is not None else logging.getLogger()
    active = redactor if redactor is not None else GLOBAL_REDACTOR
    for sink in (target, *target.handlers):
        if active not in sink.filters:
            sink.addFilter(active)
    return active
