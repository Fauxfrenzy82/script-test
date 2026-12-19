"""Central redaction for secrets embedded in provider URLs and exception messages."""
from __future__ import annotations
import os
import re

_SENSITIVE_NAME = re.compile(r"(URL|URI|KEY|TOKEN|SECRET|PASSWORD|DATABASE|AUTH|CREDENTIAL)", re.I)

def redact_secrets(value: object) -> str:
    message = str(value)
    secrets = []
    for name, secret in os.environ.items():
        if secret and _SENSITIVE_NAME.search(name):
            secrets.append(secret)
    for secret in sorted(set(secrets), key=len, reverse=True):
        message = message.replace(secret, "[REDACTED]")
    return message
