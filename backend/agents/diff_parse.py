"""Reading a unified diff (git diff's output) hunk by hunk, the one way every scan does.

Line by line guessing breaks on real diffs: an added line whose text starts with "++ "
looks like a file header, "\\ No newline at end of file" looks like a context line (and
shifts every line number after it), and git writes some paths specially: a TAB after a
path with spaces, and C-style quotes around unusual ones ("caf\\303\\251.ts"). The hunk
header says how many lines follow, so lines are read by count, not by their first
character alone.
"""

import re
from dataclasses import dataclass, field

HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
ESCAPES = {
    "n": b"\n",
    "t": b"\t",
    '"': b'"',
    "\\": b"\\",
    "a": b"\a",
    "b": b"\b",
    "f": b"\f",
    "r": b"\r",
    "v": b"\v",
}


@dataclass
class FileDiff:
    path: str  # the file's path after the change; "" for a deleted file
    added: list[tuple[int, str]] = field(default_factory=list)  # (new line number, text)


def parse(diff: str) -> list[FileDiff]:
    """Every file in the diff, in order, with the lines it adds."""
    files: list[FileDiff] = []
    old_left = new_left = line = 0
    for text in diff.split("\n"):
        if old_left > 0 or new_left > 0:
            if text.startswith("\\"):  # "\ No newline at end of file": not a line
                continue
            if text.startswith("+"):
                if files:
                    files[-1].added.append((line, text[1:]))
                line += 1
                new_left -= 1
            elif text.startswith("-"):
                old_left -= 1
            else:  # context (some tools drop the space on an empty context line)
                line += 1
                old_left -= 1
                new_left -= 1
        elif text.startswith("+++ "):
            files.append(FileDiff(path_of(text[4:])))
        elif hunk := HUNK.match(text):
            old_left = int(hunk.group(1) or 1)
            line = int(hunk.group(2))
            new_left = int(hunk.group(3) or 1)
    return files


def path_of(raw: str) -> str:
    """The repo-relative path in a "+++ " header: "" for /dev/null (a deleted file)."""
    raw = raw.rstrip("\r")
    if raw.startswith('"'):
        end = raw.rfind('"')
        raw = _unquote(raw[1:end] if end > 0 else raw[1:])
    else:
        raw = raw.split("\t", 1)[0]  # git adds a TAB after a path with spaces
    if raw == "/dev/null":
        return ""
    return raw.removeprefix("b/")


def _unquote(quoted: str) -> str:
    """Undo git's C-style quoting: backslash escapes and octal bytes (UTF-8)."""
    out, i = bytearray(), 0
    while i < len(quoted):
        char = quoted[i]
        if char == "\\" and i + 1 < len(quoted):
            following = quoted[i + 1]
            if following in "01234567":
                out.append(int(quoted[i + 1 : i + 4], 8))
                i += 4
                continue
            out += ESCAPES.get(following, following.encode())
            i += 2
            continue
        out += char.encode()
        i += 1
    return out.decode("utf-8", "replace")
