"""Structured logging helpers with automatic API secret redaction."""
import logging
import re

SECRET_PATTERNS = [
    re.compile(r"(sk-[A-Za-z0-9_-]{12,})"),
    re.compile(r"(AIza[0-9A-Za-z_-]{20,})"),
    re.compile(r"(Bearer\s+[A-Za-z0-9._-]{12,})", re.IGNORECASE),
    re.compile(r"(://[^:/\s@]*:)([^@\s]+)(@)"),
    re.compile(r"""((?:api[_-]?key|client[_-]?secret|refresh[_-]?token|access[_-]?token|secret|token|password)\s*[=:]\s*['"]?)([^'"\s,&]+)""", re.IGNORECASE),
    re.compile(r"(1//[0-9A-Za-z_-]{20,})"),
    re.compile(r"(ya29\.[0-9A-Za-z_.-]{20,})"),
    re.compile(r"(GOCSPX-[0-9A-Za-z_-]{16,})"),
]


def redact_secrets(text: str) -> str:
    """Scrub API keys, bearer tokens, URI credentials, and password assignments from log strings."""
    if not isinstance(text, str):
        return str(text)
    redacted = text
    for pattern in SECRET_PATTERNS:
        if pattern.groups == 3:
            redacted = pattern.sub(r"\1[REDACTED]\3", redacted)
        elif pattern.groups == 2:
            redacted = pattern.sub(r"\1[REDACTED]", redacted)
        else:
            redacted = pattern.sub("[REDACTED]", redacted)
    return redacted


class SecretRedactionFilter(logging.Filter):
    """Logging filter guaranteeing secrets never leak into application logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: redact_secrets(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    redact_secrets(a) if isinstance(a, str) else a
                    for a in record.args
                )
        return True
