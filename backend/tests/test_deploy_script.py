"""scripts/deploy-backend.sh refuses what it doesn't understand, before touching anything."""

import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "deploy-backend.sh"


def test_the_script_parses() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)  # noqa: S603, S607


def test_an_unknown_option_fails_first() -> None:
    done = subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT), "--sandbx"],  # noqa: S607  (a typo of --sandbox)
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1
    assert "unknown option: --sandbx" in done.stderr
    assert "Checking" not in done.stdout  # stopped before any step ran


def test_the_wait_is_bounded_and_per_deployment() -> None:
    text = SCRIPT.read_text()
    assert "WAIT_SECONDS=" in text and "deadline" in text
    assert "cliMessage" in text  # waits on this commit's deployment, not the last one
    assert "curl -fsS --max-time" in text
    assert "git status --porcelain" in text
