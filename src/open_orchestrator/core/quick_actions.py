"""Quick-action executor: named ``[[actions]]`` + template ``auto_commands``.

Two callers share this module: the on_create hook (best-effort, never
raises — a broken action shouldn't block worktree creation) and
``owt run`` (interactive, the action's exit code becomes owt's exit code).
Both resolve argv the same way so a command behaves identically regardless
of what triggered it.
"""

from __future__ import annotations

import shlex
import subprocess  # noqa: S404 — used with argv lists only, never shell=True
import tempfile
from collections.abc import Sequence
from pathlib import Path
from subprocess import CompletedProcess

from open_orchestrator.config import ActionConfig, Config
from open_orchestrator.core._path import BinaryNotFoundError, resolve_binary

DEFAULT_ACTION_TIMEOUT = 300


class QuickActionError(Exception):
    """Raised when a quick action's command can't be built or fails."""


def find_action(config: Config, name: str) -> ActionConfig | None:
    """Look up a named action from ``[[actions]]`` config."""
    for action in config.actions:
        if action.name == name:
            return action
    return None


def build_action_argv(command: str) -> list[str]:
    """Parse and resolve a quick action's command line.

    shlex-only, never a shell invocation, so shell metacharacters are inert.
    Commands that need pipes/redirects should wrap in ``sh -c '...'``.
    """
    try:
        argv = shlex.split(command)
    except ValueError as e:
        raise QuickActionError(f"Invalid command syntax {command!r}: {e}") from e
    if not argv:
        raise QuickActionError(f"Empty command: {command!r}")
    try:
        argv[0] = resolve_binary(argv[0])
    except BinaryNotFoundError as e:
        raise QuickActionError(str(e)) from e
    return argv


def run_action(
    name: str,
    command: str,
    cwd: Path,
    *,
    capture: bool = True,
    timeout: int | None = DEFAULT_ACTION_TIMEOUT,
) -> CompletedProcess[str]:
    """Execute one quick action.

    ``capture=True`` (on_create): streams output to a temp file — avoiding
    the multi-GB memory spikes a chatty install command can cause — and
    raises :class:`QuickActionError` on nonzero exit or timeout; the caller
    decides whether that's fatal.

    ``capture=False`` (``owt run``): inherits stdio so dev servers and
    watchers can stream live output, and never raises on a nonzero exit —
    the returned exit code is the caller's signal.
    """
    argv = build_action_argv(command)

    if not capture:
        try:
            return subprocess.run(argv, cwd=cwd, timeout=timeout, check=False, text=True)
        except subprocess.TimeoutExpired as e:
            raise QuickActionError(f"Action '{name}' timed out after {timeout}s") from e

    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as output_file:
        try:
            result = subprocess.run(
                argv,
                cwd=cwd,
                stdout=output_file,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as e:
            raise QuickActionError(f"Action '{name}' timed out after {timeout}s") from e

        if result.returncode != 0:
            output_file.seek(0)
            raise QuickActionError(f"Action '{name}' exited {result.returncode}: {output_file.read()}")

        return CompletedProcess(args=result.args, returncode=result.returncode, stdout="", stderr="")


def run_startup_actions(config: Config, worktree_path: str, extra_commands: Sequence[str] = ()) -> list[str]:
    """Run on_create actions plus any extra ad-hoc commands.

    ``extra_commands`` carries a resolved template's ``auto_commands`` —
    anonymous, unnamed strings run through the same executor. Never
    raises; each failure becomes a warning string, matching the
    non-fatal-by-design contract of the rest of worktree environment setup.
    """
    warnings: list[str] = []
    cwd = Path(worktree_path)

    for action in config.actions:
        if not action.on_create:
            continue
        try:
            run_action(action.name, action.command, cwd)
        except QuickActionError as e:
            warnings.append(str(e))

    for command in extra_commands:
        try:
            run_action("template", command, cwd)
        except QuickActionError as e:
            warnings.append(str(e))

    return warnings
