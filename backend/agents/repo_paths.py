"""Safe paths into a cloned repo: the one place host code turns a repo path into a file.

A repo is untrusted input. If it commits `AGENTS.md -> /proc/self/environ`, a plain
`(root / "AGENTS.md").read_text()` pastes the worker's environment (database URL, API
keys) into every agent prompt. So every host-side read or write of a repo file goes
through here:

- confine() resolves the path (following symlinks and "..") and refuses anything that
  lands outside the repo, in .git, or in a secrets file (.env, .npmrc, *.pem, ...). The
  rules run on the resolved path, so an in-repo link such as `notes -> .git/config` is
  refused too.
- read_text() / read_bytes() then open the resolved path without following a final
  symlink and only if it is a regular file. That closes the gap where a link is swapped
  in between the check and the open, and keeps a FIFO from hanging the worker.

Workspace clones also set core.symlinks=false (services/workspace.py), so committed
links arrive as plain text files; this module is the second layer, for links made
after the clone.
"""

import os
import stat
from pathlib import Path


class OutsideRepo(ValueError):
    """The path isn't a readable file inside the repo, or is off limits."""


def confine(root: Path, rel: str) -> Path:
    """The real path of `rel` inside `root`; raises OutsideRepo if it's outside, in .git,
    or a secrets file (see off_limits). The file itself need not exist (for writes)."""
    base = root.resolve()
    path = (base / rel).resolve()
    if not path.is_relative_to(base):
        raise OutsideRepo(f"{rel!r} is outside the repo")
    parts = path.relative_to(base).parts
    if parts and parts[0] == ".git":
        raise OutsideRepo("the .git folder is off limits")
    if off_limits(parts):
        raise OutsideRepo("secret files (.env, keys, credentials) are off limits")
    return path


SECRET_NAMES = {".env", ".envrc", ".npmrc", ".netrc", ".dev.vars", ".pgpass"}
SECRET_SUFFIXES = (".pem", ".key")


def off_limits(parts: tuple[str, ...]) -> bool:
    """True if any part of a repo-relative path names a secrets file (any case)."""
    for part in (p.lower() for p in parts):
        if part in SECRET_NAMES or part.endswith(SECRET_SUFFIXES):
            return True
        if part.startswith(".env.") and part != ".env.example":
            return True
    return False


def read_bytes(root: Path, rel: str) -> bytes:
    """The bytes of a regular file inside the repo. Raises OutsideRepo (outside, off
    limits, or not a regular file) or OSError (missing, unreadable)."""
    path = confine(root, rel)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if path.is_symlink():  # swapped for a link after confine()
            raise OutsideRepo(f"{rel!r} changed into a link") from exc
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OutsideRepo(f"{rel!r} is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as file:
            return file.read()
    finally:
        os.close(fd)


def read_text(root: Path, rel: str, errors: str = "strict") -> str:
    """read_bytes() decoded as UTF-8. Also raises UnicodeDecodeError when errors="strict"."""
    return read_bytes(root, rel).decode("utf-8", errors)


def is_file(root: Path, rel: str) -> bool:
    """True if `rel` is a regular file inside the repo and not off limits."""
    try:
        return confine(root, rel).is_file()
    except OutsideRepo:
        return False
