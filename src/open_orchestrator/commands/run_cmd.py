"""owt run — execute a named [[actions]] quick action on demand."""

from __future__ import annotations

from pathlib import Path

import click

from open_orchestrator.commands._shared import get_worktree_manager
from open_orchestrator.config import ConfigError, load_config
from open_orchestrator.core.quick_actions import QuickActionError, find_action, run_action
from open_orchestrator.core.worktree import WorktreeNotFoundError


@click.command("run")
@click.argument("action_name")
@click.argument("worktree", required=False)
def run_action_cmd(action_name: str, worktree: str | None) -> None:
    """Run a named quick action from [[actions]] config.

    Runs in the given worktree's directory, or the current directory if
    omitted. Output streams live (dev servers, watchers, etc.) — the
    action's exit code becomes owt's exit code.

    Examples:
        owt run dev
        owt run test auth-jwt
    """
    try:
        config = load_config()
    except ConfigError as e:
        raise click.ClickException(str(e)) from e

    action = find_action(config, action_name)
    if action is None:
        names = ", ".join(a.name for a in config.actions) or "(none configured)"
        raise click.ClickException(f"Unknown action '{action_name}'. Available: {names}")

    if worktree:
        try:
            cwd = get_worktree_manager().get(worktree).path
        except WorktreeNotFoundError as e:
            raise click.ClickException(str(e)) from e
    else:
        cwd = Path.cwd()

    try:
        result = run_action(action.name, action.command, cwd, capture=False, timeout=None)
    except QuickActionError as e:
        raise click.ClickException(str(e)) from e

    if result.returncode != 0:
        raise SystemExit(result.returncode)


def register(main: click.Group) -> None:
    """Register the run command on the main CLI group."""
    main.add_command(run_action_cmd)
