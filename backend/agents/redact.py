"""Token-shaped strings: found in code the agents add (the gate's secret scan) and
blanked out of anything a tool shows a model, so a key that slipped into a repo file or
a command's output never reaches a prompt."""

import re

SECRETS = {
    "AWS access key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "GitHub token": re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,}"),
    "API key (sk-...)": re.compile(r"\bsk-(or-|proj-|ant-)?[A-Za-z0-9_-]{24,}"),
    "Stripe live key": re.compile(r"\b[sr]k_live_[A-Za-z0-9]{16,}"),
    "Slack token": re.compile(r"xox[abposr]-[A-Za-z0-9-]{10,}"),
    "Google API key": re.compile(r"AIza[0-9A-Za-z_-]{35}"),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    # A signed token (header.payload.signature, both JSON parts base64url of "{\"")
    "JWT": re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{16,}"),
}

# Only redacted, not a gate finding: example URLs with passwords are common in tests
CONNECTION_PASSWORD = re.compile(r"\b([a-z][a-z0-9+.-]*://[^:/@\s]+:)[^@\s]+@", re.IGNORECASE)


def redact(text: str) -> str:
    """text with every token-shaped string replaced by a marker naming its kind."""
    for kind, pattern in SECRETS.items():
        text = pattern.sub(f"[redacted {kind}]", text)
    return CONNECTION_PASSWORD.sub(r"\1[redacted]@", text)
