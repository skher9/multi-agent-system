"""The tools a coding agent uses on a repo: look around, change files, run things.

The model asks for a tool by name with JSON arguments; call() checks the arguments,
runs the tool, and returns plain text for the model to read. Problems come back as
"ERROR: ..." text, not exceptions, so the model can correct itself and carry on.

File tools work on the host, locked to the repo folder. Commands run in the sandbox.
"""

import hashlib
import json
import re
import shlex
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents import recordings, repo_paths, skills
from agents.project_context import context_files
from agents.redact import redact
from services import sandbox_e2b
from services.sandbox import SandboxLimits
from services.workspace import Workspace

# Never listed or searched: generated, huge, or not ours to read.
SKIP_DIRS = {".git", "node_modules", ".next", "test-results", "playwright-report"}
MAX_LIBRARY_READS = 3  # looks into node_modules per agent run
# `run` used to read files: the read tools do that (and their output is cut to fit)
SHELL_READ = re.compile(r"^(cd \S+ && )?(cat|head|tail|less|more|sed -n|ls|find|grep|tree|wc)\b")
E2E_COMMAND = re.compile(r"test:e2e|playwright test|\bplaywright\b")
# Running the app is QA's job and the final checks build it: not the developer's
APP_RUN = re.compile(
    r"\bpnpm (run )?(build|start|dev)\b|\bnext (build|start|dev)\b|\bcurl\b|\bpkill\b"
)
GIT_COMMAND = re.compile(r"(^|[;&|]\s*)git\b")
MAX_LIST_ENTRIES = 300
MAX_SEARCH_MATCHES = 100
MAX_READ_LINES = 400
MAX_OUTPUT_LINES = 80  # long command output is cut to its last lines, where errors usually are
COMMAND_TIMEOUT_SECONDS = 5 * 60
E2E_TIMEOUT_SECONDS = 12 * 60  # a production build, a server start, then a browser
TIMED_OUT = -1  # the exit code _sandbox reports for a command that ran out of time
E2E = "pnpm test:e2e"
# Inside node_modules: ignored by git, so the report never ends up in a commit.
TEST_REPORT = "node_modules/.cache/vitest-report.json"

# What "done" means for code: every one must pass. Commands in the repo's package.json.
CHECKS = {"lint": "pnpm lint", "typecheck": "pnpm typecheck", "unit tests": "pnpm test"}
# The gate also builds the app, when the repo has a build script: some mistakes pass
# lint, typecheck and unit tests and only fail the build (seen on the benchmark: a route
# option the repo's Next.js config doesn't allow).
BUILD_CHECK = ("build", "pnpm build")
INSTALL = "pnpm install --frozen-lockfile --prefer-offline"
TEST_FILE = re.compile(r"(\.test\.|\.spec\.|(^|/)__tests__/)")

ANSI_ESCAPES = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")  # terminal colour codes


class ToolError(Exception):
    """A problem the model should read and fix, e.g. a path outside the repo."""


# One model per tool: its fields are the arguments, its docstring the description
# the model sees, and its JSON schema goes in the tool definition.
class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ListFiles(ToolArgs):
    """List files and folders under a path (generated folders like node_modules are skipped)."""

    path: str = Field(default=".", description="Folder relative to the repo root")


class Search(ToolArgs):
    """Find lines containing some exact text, across all files under a path."""

    text: str = Field(min_length=1, description="Exact text to find (case-sensitive, not a regex)")
    path: str = Field(default=".", description="Folder or file to search in")


class ReadFile(ToolArgs):
    """Read a file with line numbers. Large files: read a line range."""

    path: str
    start_line: int = Field(default=1, ge=1)
    end_line: int | None = Field(default=None, ge=1, description="Inclusive; default: up to 400")


class EditFile(ToolArgs):
    """Replace one exact piece of text in a file. old_text must appear exactly once."""

    path: str
    old_text: str = Field(description="Copied exactly from the file, including spaces")
    new_text: str


class CreateFile(ToolArgs):
    """Create a new file (and its folders). Fails if the file exists; use edit_file then."""

    path: str
    content: str


class DeleteFile(ToolArgs):
    """Delete a file the plan says to remove."""

    path: str


class Run(ToolArgs):
    """Run a shell command in the sandbox at the repo root (e.g. "pnpm lint")."""

    command: str


class LoadSkill(ToolArgs):
    """Load a skill from <skills>: short, checked know-how for this repo (e.g. how unit
    tests work here). Cheaper and more exact than reading library docs."""

    name: str


class RunTests(ToolArgs):
    """Run the unit tests and get a pass/fail list with failure messages."""


TOOL_ARGS: dict[str, type[ToolArgs]] = {
    "list_files": ListFiles,
    "search": Search,
    "read_file": ReadFile,
    "edit_file": EditFile,
    "create_file": CreateFile,
    "delete_file": DeleteFile,
    "run": Run,
    "run_tests": RunTests,
    "load_skill": LoadSkill,
}


# The tools that only look: what the planner gets. RepoTools.call runs any tool, so
# the planner's dispatcher checks names against this before calling it.
READ_ONLY_TOOLS = ("list_files", "search", "read_file", "load_skill")


def tool_definitions() -> list[dict[str, Any]]:
    """The tools in the format chat() sends to the model."""
    return definitions(TOOL_ARGS)


def definitions(tools: Mapping[str, type[BaseModel]]) -> list[dict[str, Any]]:
    """Tool definitions for chat() from {name: argument model}."""
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": (args.__doc__ or "").strip(),
                "parameters": _parameters(args),
            },
        }
        for name, args in tools.items()
    ]


def _parameters(args: type[BaseModel]) -> dict[str, Any]:
    schema = args.model_json_schema()
    schema.pop("title", None)
    schema.pop("description", None)  # already the tool's description
    return schema


class RepoTools:
    def __init__(
        self,
        workspace: Workspace,
        typecheck_after_edit: bool = True,
        *,
        browser_tests: bool = True,
        context_given: bool = False,
        has_design: bool = False,
    ) -> None:
        """browser_tests: may `run` the e2e tests (QA yes, the developer no: the browser
        tests are QA's job). context_given: the agent got <project_context>, so reading
        its files is answered from there. has_design: the run has a Figma design (its
        skill can be loaded)."""
        self._ws = workspace
        self._root = workspace.path.resolve()
        self._typecheck_after_edit = typecheck_after_edit
        self._browser_tests = browser_tests
        self._context_files = set(context_files(self._root)) if context_given else set()
        # path -> (call number, content hash, lines 1..n already shown); call 0 = given
        self._reads: dict[str, tuple[int, str, int]] = {}
        self._calls = 0
        self._library_reads = 0
        self._skills_loaded: set[str] = set()
        self._has_design = has_design
        self.changed_files: set[str] = set()  # for the handoff: what the agent touched
        self.deleted_files: set[str] = set()  # of those, the ones it deleted
        self._installed = False  # packages: installed on first need (see _needs_packages)
        # Seconds spent in the sandbox, by kind of work -> [total seconds, runs]
        self.sandbox_time: dict[str, list[float]] = {}
        self._handlers: dict[str, Callable[[Any], str]] = {
            "list_files": self._list_files,
            "search": self._search,
            "read_file": self._read_file,
            "edit_file": self._edit_file,
            "create_file": self._create_file,
            "delete_file": self._delete_file,
            "run": self._run,
            "run_tests": self._run_tests,
            "load_skill": self._load_skill,
        }

    def call(self, name: str, arguments: str) -> str:
        """Run one tool call from the model. Always returns text, never raises."""
        args_model = TOOL_ARGS.get(name)
        if args_model is None:
            return f"ERROR: unknown tool {name!r}. Tools: {', '.join(TOOL_ARGS)}"
        try:
            args = args_model.model_validate(json.loads(arguments or "{}"))
        except (json.JSONDecodeError, ValidationError) as exc:
            return f"ERROR: bad arguments for {name}: {exc}"
        self._calls += 1
        try:
            result = self._handlers[name](args)
        except ToolError as exc:
            result = f"ERROR: {exc}"
        # An odd call (a NUL in a path, editing a binary file, creating a file under a
        # file, a truncated test report) is the model's to fix, never a crashed run.
        # UnicodeDecodeError and JSONDecodeError are ValueErrors.
        except (OSError, ValueError, KeyError, TypeError) as exc:
            result = f"ERROR: {name} failed: {type(exc).__name__}: {exc}"
        return redact(result)  # a key in a file or a command's output never reaches a prompt

    # --- Paths -------------------------------------------------------------

    def _resolve(self, rel: str) -> Path:
        """Turn a model-given path into a real path, refusing anything outside the repo,
        in .git or a secrets file (see repo_paths.confine)."""
        try:
            return repo_paths.confine(self._root, rel)
        except repo_paths.OutsideRepo as exc:
            raise ToolError(str(exc)) from exc

    def _rel(self, path: Path) -> str:
        return path.relative_to(self._root).as_posix()

    def _walk(self, start: Path) -> list[Path]:
        if start.is_file():
            return [start]
        found = []
        for path in sorted(start.rglob("*")):
            # Skip generated folders below the start, but not the start itself, so asking
            # for node_modules/next/dist/docs directly works
            if SKIP_DIRS.intersection(path.relative_to(start).parts):
                continue
            if not path.resolve().is_relative_to(self._root):
                continue  # a link out of the repo: neither list nor search it
            if repo_paths.off_limits(path.relative_to(self._root).parts):
                continue  # .env and other secrets files
            found.append(path)
        return found

    def mark_given(self, paths: list[str]) -> None:
        """Files handed to the agent in full in its task (e.g. <plan_files>,
        <changed_files>): reading them again while unchanged is answered with "given
        above". Only pass files that really were included in full."""
        for rel in paths:
            try:
                data = repo_paths.read_bytes(self._root, rel)
            except (repo_paths.OutsideRepo, OSError):
                continue
            lines = len(data.decode("utf-8", "replace").splitlines())
            self._reads[rel] = (0, hashlib.sha256(data).hexdigest(), lines)

    def forget_reads(self, paths: list[str]) -> None:
        """The conversation no longer holds these files (old tool results were cleared):
        reading them again must work."""
        for asked in paths:
            try:
                self._reads.pop(self._rel(repo_paths.confine(self._root, asked)), None)
            except repo_paths.OutsideRepo:
                continue

    def _sandbox_only(self, path: Path) -> bool:
        """True for paths that exist only in the E2B sandbox (node_modules, .next): there,
        packages are installed in the sandbox and not copied back to the host."""
        parts = path.relative_to(self._root).parts
        return bool(parts) and parts[0] in sandbox_e2b.SANDBOX_ONLY and sandbox_e2b.enabled()

    def _in_sandbox(self, command: str) -> str:
        exit_code, output = self._sandbox(command, timeout_seconds=60)
        if exit_code != 0 and not output:
            raise ToolError("not found")
        return output

    # --- Looking around ----------------------------------------------------

    def _list_files(self, args: ListFiles) -> str:
        start = self._resolve(args.path)
        self._count_library(start)
        self._needs_packages(start)
        if self._sandbox_only(start):
            rel = shlex.quote(self._rel(start))
            return self._in_sandbox(
                f"test -d {rel} || {{ echo {rel} is not a folder; exit 1; }}; "
                f"find {rel} -mindepth 1 -maxdepth 2 -not -path '*/node_modules/*/node_modules/*'"
                f" | sort | head -n {MAX_LIST_ENTRIES}"
            )
        if not start.is_dir():
            raise ToolError(f"{args.path!r} is not a folder")
        entries = [self._rel(p) + ("/" if p.is_dir() else "") for p in self._walk(start)]
        if len(entries) > MAX_LIST_ENTRIES:
            hidden = len(entries) - MAX_LIST_ENTRIES
            entries = [*entries[:MAX_LIST_ENTRIES], f"... {hidden} more; list a subfolder"]
        return "\n".join(entries) or "(empty)"

    def _search(self, args: Search) -> str:
        start = self._resolve(args.path)
        self._count_library(start)
        self._needs_packages(start)
        if self._sandbox_only(start):
            return (
                self._in_sandbox(
                    f"grep -rnIF -- {shlex.quote(args.text)} {shlex.quote(self._rel(start))}"
                    f" | cut -c1-300 | head -n {MAX_SEARCH_MATCHES}"
                )
                or "no matches"
            )
        matches = []
        for path in self._walk(start):
            if not path.is_file():
                continue
            try:
                lines = repo_paths.read_text(self._root, self._rel(path)).splitlines()
            except (repo_paths.OutsideRepo, UnicodeDecodeError, OSError):
                continue  # binary, unreadable or off-limits file
            for number, line in enumerate(lines, start=1):
                if args.text in line:
                    matches.append(f"{self._rel(path)}:{number}: {line.strip()[:200]}")
                    if len(matches) == MAX_SEARCH_MATCHES:
                        return "\n".join([*matches, "... more matches; narrow the search"])
        return "\n".join(matches) or "no matches"

    def _read_file(self, args: ReadFile) -> str:
        path = self._resolve(args.path)
        rel = self._rel(path)
        if rel in self._context_files and rel not in self.changed_files:
            return f"{rel} is in <project_context> above, as it is now: use that."
        self._count_library(path)
        self._needs_packages(path)
        if self._sandbox_only(path):
            end = args.end_line or args.start_line + MAX_READ_LINES - 1
            end = min(end, args.start_line + MAX_READ_LINES - 1)
            rel = shlex.quote(self._rel(path))
            return self._in_sandbox(
                f"test -f {rel} || {{ echo {rel} is not a file; exit 1; }}; "
                f"awk 'NR>={args.start_line} && NR<={end}"
                f' {{ printf "%5d  %s\\n", NR, $0 }}\' {rel}'
            )
        if not path.is_file():
            raise ToolError(f"{args.path!r} is not a file")
        data = path.read_bytes()
        try:
            lines = data.decode().splitlines()
        except UnicodeDecodeError as exc:
            raise ToolError(f"{args.path!r} is not a text file") from exc
        end = min(args.end_line or args.start_line + MAX_READ_LINES - 1, len(lines))
        end = min(end, args.start_line + MAX_READ_LINES - 1)
        digest = hashlib.sha256(data).hexdigest()
        if refusal := self._already_shown(rel, digest, args, end, len(lines)):
            return refusal
        shown = [f"{n:>5}  {lines[n - 1]}" for n in range(args.start_line, end + 1)]
        footer = f"\n(lines {args.start_line}-{end} of {len(lines)})" if end < len(lines) else ""
        return ("\n".join(shown) or "(empty file)") + footer

    def _already_shown(self, rel: str, digest: str, args: ReadFile, end: int, total: int) -> str:
        """The answer to a repeat read of lines the agent already has, or "" (and the
        read is recorded). Only a range already shown is refused: the rest of a long
        file can always be read."""
        call, seen_digest, shown = self._reads.get(rel, (0, "", 0))
        if seen_digest != digest:
            shown = 0  # never read, or changed since
        if seen_digest == digest and args.start_line <= end <= shown:
            if call == 0:
                return f"{rel} was given to you in full above, unchanged since: use that."
            if shown >= total:
                return (
                    f"{rel} is unchanged since you read it in full at tool call {call}: "
                    "it is still above in this conversation, use that copy."
                )
            return (
                f"lines {args.start_line}-{end} of {rel} are unchanged since you read them at "
                f"tool call {call}: they are still above in this conversation, use that copy."
            )
        if args.start_line <= shown + 1:  # extends what's been seen from line 1
            self._reads[rel] = (self._calls, digest, max(shown, end))
        return ""

    def _load_skill(self, args: LoadSkill) -> str:
        if args.name in self._skills_loaded:
            return f"The {args.name} skill is already loaded above in this conversation."
        try:
            body = skills.load(self._root, args.name, has_design=self._has_design)
        except KeyError as exc:
            raise ToolError(str(exc.args[0])) from exc
        self._skills_loaded.add(args.name)
        return body

    # --- Changing files ----------------------------------------------------

    def _edit_file(self, args: EditFile) -> str:
        path = self._resolve(args.path)
        if not path.is_file():
            raise ToolError(f"{args.path!r} doesn't exist; use create_file")
        text = path.read_text()
        count = text.count(args.old_text)
        if count != 1:
            raise ToolError(
                f"old_text appears {count} times in {args.path}; it must appear exactly once "
                "(include more surrounding lines to make it unique)"
            )
        path.write_text(text.replace(args.old_text, args.new_text))
        self.changed_files.add(self._rel(path))
        self.deleted_files.discard(self._rel(path))
        return f"Edited {args.path}." + self._after_edit()

    def _create_file(self, args: CreateFile) -> str:
        path = self._resolve(args.path)
        if path.exists():
            raise ToolError(f"{args.path!r} already exists; use edit_file")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(args.content)
        self.changed_files.add(self._rel(path))
        self.deleted_files.discard(self._rel(path))
        return f"Created {args.path}." + self._after_edit()

    def _delete_file(self, args: DeleteFile) -> str:
        path = self._resolve(args.path)
        if not path.is_file():
            raise ToolError(f"{args.path!r} is not a file")
        path.unlink()
        self.changed_files.add(self._rel(path))
        self.deleted_files.add(self._rel(path))
        return f"Deleted {args.path}." + self._after_edit()

    def _after_edit(self) -> str:
        """Type-check after every change (System Design doc), so mistakes surface at once."""
        if not self._typecheck_after_edit:
            return ""
        result = self._sandbox("pnpm typecheck", label="typecheck after edits")
        return " Type-check passed." if result[0] == 0 else f" Type-check FAILED:\n{result[1]}"

    # --- Running things ----------------------------------------------------

    def _run(self, args: Run) -> str:
        command = args.command.strip()
        if SHELL_READ.match(command):
            raise ToolError(
                "use read_file, list_files or search to look at files: they are cheaper, "
                "and node_modules works there too"
            )
        if GIT_COMMAND.search(command):
            raise ToolError(
                "git isn't available here: your changes are committed and pushed for you"
            )
        if not self._browser_tests and APP_RUN.search(command):
            raise ToolError(
                "don't build, start or call the app: the final checks build it and QA runs "
                "it. Run the checks (lint, typecheck) and the unit tests (run_tests)."
            )
        if not self._browser_tests and E2E_COMMAND.search(command):
            raise ToolError(
                "the browser tests are QA's job, after you finish: run the unit tests "
                "(run_tests) and the checks instead"
            )
        exit_code, output = self._sandbox(args.command)
        return f"exit code {exit_code}\n{output}"

    def _run_tests(self, _args: RunTests) -> str:
        report = self._root / TEST_REPORT
        report.unlink(missing_ok=True)
        exit_code, output = self._sandbox(
            f"pnpm exec vitest run --reporter=json --outputFile={TEST_REPORT}", label="unit tests"
        )
        try:
            text = repo_paths.read_text(self._root, TEST_REPORT)
        except (repo_paths.OutsideRepo, OSError, UnicodeDecodeError):
            # The tests didn't even start (e.g. a syntax error): show the raw output.
            return f"Tests could not run (exit code {exit_code}):\n{output}"
        try:
            return summarise_test_report(json.loads(text))
        except json.JSONDecodeError:  # cut short, e.g. the run timed out mid-write
            return f"The test report was incomplete (exit code {exit_code}):\n{output}"

    def install(self) -> str:
        """Install the repo's packages; return "" on success, else the error output.
        Skipped when this workspace already has them for the same lockfile (an earlier
        subtask's or agent's install), which saves a sandbox round trip each time."""
        lock = self._lock_hash()
        if lock and self._ws.installed_lock == lock:
            self._installed = True
            return ""
        exit_code, output = self._sandbox(INSTALL, label="install")
        self._installed = exit_code == 0
        if self._installed:
            self._ws.installed_lock = lock
        return "" if exit_code == 0 else f"install failed (exit {exit_code}):\n{output}"

    def _lock_hash(self) -> str:
        """What the installed packages depend on: package.json and the lockfile."""
        digest = hashlib.sha256()
        found = False
        for name in ("package.json", "pnpm-lock.yaml"):
            try:
                digest.update(repo_paths.read_bytes(self._root, name))
            except (repo_paths.OutsideRepo, OSError):
                continue
            found = True
        return digest.hexdigest() if found else ""

    def time_summary(self) -> str:
        """Where the sandbox time went, for the run's timeline; "" if it never ran."""
        parts = [
            f"{name} {seconds:.0f}s" + (f" ({runs:.0f} runs)" if runs > 1 else "")
            for name, (seconds, runs) in self.sandbox_time.items()
        ]
        return "Sandbox time: " + ", ".join(parts) if parts else ""

    def _count_library(self, path: Path) -> None:
        """Library code (node_modules) is read only a little: the project's facts are in
        <project_context>, and browsing a library's internals rarely helps a ticket."""
        parts = path.relative_to(self._root).parts
        if parts and parts[0] == "node_modules":
            self._library_reads += 1
            if self._library_reads > MAX_LIBRARY_READS:
                raise ToolError(
                    f"library budget used ({MAX_LIBRARY_READS} looks into node_modules): "
                    "work from <project_context> and the repo's own code"
                )

    def _needs_packages(self, path: Path) -> None:
        """Install packages the first time an agent looks inside node_modules, instead of
        always up front: most plans never open library code, and installing takes time."""
        parts = path.relative_to(self._root).parts
        if not self._installed and parts and parts[0] == "node_modules":
            if error := self.install():
                raise ToolError(f"packages couldn't be installed: {error[-300:]}")

    def has_build_script(self) -> bool:
        try:
            package = json.loads(repo_paths.read_text(self._root, "package.json"))
            scripts = package.get("scripts", {})
        except (repo_paths.OutsideRepo, OSError, ValueError, AttributeError):
            return False
        return isinstance(scripts, dict) and "build" in scripts

    def run_checks(self, *, build: bool = False, only: tuple[str, ...] = ()) -> list[str]:
        """Run every check in CHECKS; return the failures with their output (empty: all pass).
        build=True (the gate) also builds the app, if the repo has a build script.
        only: just these checks (e.g. QA's tests need lint and typecheck, not unit tests)."""
        failures = []
        checks = {name: CHECKS[name] for name in only} if only else dict(CHECKS)
        if build and self.has_build_script():
            checks[BUILD_CHECK[0]] = BUILD_CHECK[1]
        for name, command in checks.items():
            exit_code, output = self._sandbox(command, label="checks")
            if exit_code != 0:
                failures.append(f"{name} failed (exit code {exit_code}):\n{output}")
        return failures

    def run_e2e(self, record_to: Path | None = None) -> tuple[int, str]:
        """The browser tests (Playwright): exit code and output.
        record_to: a host folder that gets a video of every test and a JSON report
        (agents/recordings.py). A repo that can't be recorded gets a plain run."""
        base = recordings.base_config(self._root) if record_to is not None else None
        if record_to is None or base is None:
            return self._sandbox(E2E, timeout_seconds=E2E_TIMEOUT_SECONDS, label="browser tests")
        recordings.clear(record_to)
        config = self._root / recordings.RECORD_CONFIG
        config.write_text(recordings.record_config(base))
        try:
            exit_code, output = self._sandbox(
                f"{E2E} -c {recordings.RECORD_CONFIG}",
                timeout_seconds=E2E_TIMEOUT_SECONDS,
                label="browser tests",
                extra_mounts=((record_to, recordings.MOUNT),),
            )
        finally:
            config.unlink(missing_ok=True)
        timed_out = exit_code == TIMED_OUT
        if not timed_out and exit_code != 0 and not (record_to / recordings.REPORT).is_file():
            # No report: our config broke the run (e.g. an older Playwright). Run it plain.
            # Not after a timeout: that was the tests, and a plain run would wait as long
            return self._sandbox(E2E, timeout_seconds=E2E_TIMEOUT_SECONDS, label="browser tests")
        return exit_code, recordings.agent_output(output, record_to)

    def _sandbox(
        self,
        command: str,
        timeout_seconds: int = COMMAND_TIMEOUT_SECONDS,
        *,
        label: str = "other commands",
        extra_mounts: tuple[tuple[Path, str], ...] = (),
    ) -> tuple[int, str]:
        started = time.monotonic()
        limits = SandboxLimits(timeout_seconds=timeout_seconds)
        shell = ["bash", "-c", command]
        if extra_mounts:
            result = self._ws.run(shell, limits, extra_mounts=extra_mounts)
        else:
            result = self._ws.run(shell, limits)
        spent = self.sandbox_time.setdefault(label, [0.0, 0])
        spent[0] += time.monotonic() - started
        spent[1] += 1
        if result.timed_out:
            if sandbox_e2b.enabled():
                # E2B threw the sandbox away, and its node_modules with it: the next
                # command gets a fresh box, so the packages must be installed again
                self._installed = False
                self._ws.installed_lock = ""
            return TIMED_OUT, f"timed out after {timeout_seconds // 60} minutes"
        return result.exit_code, clean_output(result.stdout + result.stderr)


def clean_output(text: str) -> str:
    """Strip colour codes and keep the last lines, where errors usually are."""
    lines = ANSI_ESCAPES.sub("", text).strip().splitlines()
    if len(lines) > MAX_OUTPUT_LINES:
        cut = len(lines) - MAX_OUTPUT_LINES
        lines = [f"... ({cut} earlier lines cut)", *lines[-MAX_OUTPUT_LINES:]]
    return "\n".join(lines)


def summarise_test_report(report: Any) -> str:
    """vitest's JSON report as a short pass/fail list for the model. The report comes
    from the sandbox and may be cut short, so every field is optional."""
    if not isinstance(report, dict):
        return "The test report couldn't be read."
    lines = [
        f"{report.get('numPassedTests', '?')} passed, {report.get('numFailedTests', '?')} failed "
        f"(of {report.get('numTotalTests', '?')})"
    ]
    for file in _dicts(report.get("testResults")):
        tests = _dicts(file.get("assertionResults"))
        for test in tests:
            status = str(test.get("status", "unknown"))
            mark = "PASS" if status == "passed" else status.upper()
            lines.append(f"{mark}  {test.get('fullName', '')}")
            for message in test.get("failureMessages") or []:
                lines.append("      " + clean_output(str(message)).replace("\n", "\n      ")[:1000])
        # A test file that crashed before its tests ran reports only a message.
        if file.get("status") == "failed" and not tests:
            message = clean_output(str(file.get("message", "")))
            lines.append(f"FAILED TO LOAD  {file.get('name', '')}\n      {message}")
    return "\n".join(lines)


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []
