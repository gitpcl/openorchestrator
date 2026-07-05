"""Action dispatcher for control-plane rows.

Maps ``(SectionKind, RowAction)`` (or just ``key``) to a callable that
performs the action against the supplied runtime. The dispatcher is where the
UI hands off *row-triggered* actions to subprocess / tmux / herdr — the view
layer only knows about rows and key presses. Free-form, non-row entry points
(e.g. ``start_work`` for the ``n`` key) live in this module too but are called
directly rather than through the row dispatch table.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import subprocess  # noqa: S404 — used with argv lists only, never shell=True
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from open_orchestrator.core._path import resolve_binary
from open_orchestrator.core._subprocess import GIT_TIMEOUT
from open_orchestrator.core.merge import MergeError, MergeManager
from open_orchestrator.core.worktree import WorktreeNotFoundError
from open_orchestrator.models.control_plane import ControlPlaneRow, RowAction, SectionKind

logger = logging.getLogger(__name__)


@dataclass
class ActionResult:
    """Outcome of one dispatched action."""

    ok: bool
    message: str
    detail: str = ""
    handoff: bool = False


ActionCallable = Callable[["ControlPlaneRow", "ControlPlaneRuntime"], Awaitable[ActionResult]]


@dataclass
class ControlPlaneRuntime:
    """Bundle of dependencies an action may touch.

    Held by the view and passed to the dispatcher. Each action receives
    this and the row it was dispatched against.
    """

    repo_root: str
    backend_attach: Callable[[str], Awaitable[ActionResult]] | None = None
    editor: str = ""

    def __post_init__(self) -> None:
        if not self.editor:
            self.editor = os.environ.get("EDITOR", "")


async def _run_owt(args: list[str], cwd: str, *, timeout: float = 120.0) -> ActionResult:
    """Invoke ``owt`` as a subprocess and surface the result."""
    cmd = ["owt", *args]
    try:
        proc = await asyncio.create_subprocess_exec(  # noqa: S603
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        return ActionResult(ok=False, message=f"timed out: {' '.join(cmd[:3])}")
    except OSError as err:
        return ActionResult(ok=False, message=f"failed to launch {cmd[0]}: {err}")

    if proc.returncode == 0:
        last_line = (stdout.decode(errors="replace").strip().splitlines() or [""])[-1]
        return ActionResult(ok=True, message=last_line or "ok")
    err_line = (stderr.decode(errors="replace").strip().splitlines() or [""])[-1]
    return ActionResult(ok=False, message=err_line or "non-zero exit", detail=stderr.decode(errors="replace"))


async def action_ship(row: ControlPlaneRow, runtime: ControlPlaneRuntime) -> ActionResult:
    worktree = row.meta.get("worktree") or row.name
    return await _run_owt(["ship", worktree, "--yes"], runtime.repo_root)


async def action_merge(row: ControlPlaneRow, runtime: ControlPlaneRuntime) -> ActionResult:
    worktree = row.meta.get("worktree") or row.name
    return await _run_owt(["merge", worktree], runtime.repo_root)


async def action_attach(row: ControlPlaneRow, runtime: ControlPlaneRuntime) -> ActionResult:
    worktree = row.meta.get("worktree") or row.name
    if runtime.backend_attach is not None:
        return await runtime.backend_attach(worktree)
    return await _run_owt(["attach", worktree], runtime.repo_root)


async def action_delete(row: ControlPlaneRow, runtime: ControlPlaneRuntime) -> ActionResult:
    """Delete the worktree. The view must confirm before dispatching this —
    ``--yes`` skips ``owt delete``'s own confirmation prompt."""
    worktree = row.meta.get("worktree") or row.name
    return await _run_owt(["delete", worktree, "--yes"], runtime.repo_root)


async def action_fix(row: ControlPlaneRow, runtime: ControlPlaneRuntime) -> ActionResult:
    """Open the conflicted files (or the worktree path) in ``$EDITOR``."""
    if not runtime.editor:
        return ActionResult(ok=False, message="$EDITOR is not set")
    worktree = row.meta.get("worktree") or row.name
    files = row.meta.get("files", "")
    target = files if files else worktree
    editor_argv = shlex.split(runtime.editor) + shlex.split(target)
    try:
        subprocess.Popen(  # noqa: S603 — argv list, no shell
            editor_argv,
            cwd=runtime.repo_root,
            start_new_session=True,
        )
    except OSError as err:
        return ActionResult(ok=False, message=f"failed to launch editor: {err}")
    return ActionResult(ok=True, message=f"opened {target} in editor", handoff=True)


# ── start work (not a row action — invoked from the control-plane "n" key) ──


def build_start_args(task: str, mode: str) -> list[str] | None:
    """Map a (task, mode) pick to the ``owt`` argv that starts it.

    ``single`` starts one worktree; ``workflow`` starts a plan-first native
    Claude workflow in one worktree. Returns ``None`` for an unknown mode.
    Pure and side-effect-free so it can be unit-tested and reused to render a
    command preview before execution. Lives here (not in the view) so the view
    stays dumb.
    """
    if mode == "single":
        return ["new", task, "--yes"]
    if mode == "workflow":
        return ["new", task, "--workflow", "--yes"]
    return None


async def start_work(task: str, mode: str, repo_root: str) -> ActionResult:
    """Start new work from the control plane by invoking the matching ``owt`` verb."""
    args = build_start_args(task, mode)
    if args is None:
        return ActionResult(ok=False, message=f"cannot start mode '{mode}'")
    return await _run_owt(args, repo_root, timeout=120.0)


# ── diff review (suspend-to-pager; not a row-dispatch entry — see view) ──


def resolve_diff_refs(repo_root: str, worktree: str) -> tuple[str, str]:
    """Resolve ``(base, branch)`` refs for a diff review.

    ``worktree`` is looked up via ``MergeManager``; if it isn't a known
    worktree, it's treated as a bare branch name (branch-mode session,
    mirrors ``_detect_session_type`` in ``merge_cmds``). Raises
    ``ValueError`` with a friendly message when no base branch can be
    determined (detached HEAD, no main/master/develop, no origin/HEAD).
    """
    merge_manager = MergeManager(repo_path=Path(repo_root))
    try:
        branch = merge_manager.wt_manager.get(worktree).branch
    except WorktreeNotFoundError:
        branch = worktree
    try:
        base = merge_manager.get_base_branch(branch)
    except MergeError as err:
        raise ValueError(str(err)) from err
    return base, branch


def build_diff_args(repo_root: str, base: str, branch: str) -> list[str]:
    """Build the ``git diff`` argv for a PR-style (three-dot) diff."""
    return [resolve_binary("git"), "-C", repo_root, "diff", f"{base}...{branch}"]


def has_diff(repo_root: str, base: str, branch: str) -> bool:
    """Whether ``base...branch`` has any changes, without materializing them."""
    proc = subprocess.run(  # noqa: S603 — argv list, no shell
        [resolve_binary("git"), "-C", repo_root, "diff", "--quiet", f"{base}...{branch}"],
        check=False,
        timeout=GIT_TIMEOUT,
    )
    return proc.returncode != 0


_DEFAULT_TABLE: dict[tuple[SectionKind, RowAction], ActionCallable] = {
    (SectionKind.NEEDS_YOU, RowAction.FIX): action_fix,
    (SectionKind.NEEDS_YOU, RowAction.ATTACH): action_attach,
    (SectionKind.NEEDS_YOU, RowAction.DELETE): action_delete,
    (SectionKind.READY_TO_SHIP, RowAction.SHIP): action_ship,
    (SectionKind.READY_TO_SHIP, RowAction.MERGE): action_merge,
    (SectionKind.READY_TO_SHIP, RowAction.ATTACH): action_attach,
    (SectionKind.READY_TO_SHIP, RowAction.DELETE): action_delete,
    (SectionKind.IN_FLIGHT, RowAction.ATTACH): action_attach,
    (SectionKind.IN_FLIGHT, RowAction.DELETE): action_delete,
}


class ControlPlaneActions:
    """The dispatcher.

    Resolves ``dispatch(row, key)`` to a coroutine. Keys are single
    characters (the ``RowAction`` enum value), but you can also pass a
    ``RowAction`` directly.
    """

    def __init__(
        self,
        runtime: ControlPlaneRuntime,
        *,
        table: dict[tuple[SectionKind, RowAction], ActionCallable] | None = None,
    ) -> None:
        self._runtime = runtime
        self._table = dict(_DEFAULT_TABLE)
        if table:
            self._table.update(table)

    def resolve(self, row: ControlPlaneRow, key: str | RowAction) -> ActionCallable | None:
        """Return the callable that handles ``(row, key)``, or None."""
        action = _coerce_action(key)
        if action is None or action not in row.actions:
            return None
        return self._table.get((row.section, action))

    async def dispatch(self, row: ControlPlaneRow, key: str | RowAction) -> ActionResult:
        """Resolve and invoke. Returns a friendly error result if unhandled."""
        handler = self.resolve(row, key)
        if handler is None:
            return ActionResult(
                ok=False,
                message=f"No action '{key}' for {row.section.value} row",
            )
        try:
            return await handler(row, self._runtime)
        except Exception as err:  # noqa: BLE001
            logger.exception("Action %s failed for %s", key, row.id)
            return ActionResult(ok=False, message=f"action error: {err}")

    @property
    def runtime(self) -> ControlPlaneRuntime:
        return self._runtime


def _coerce_action(key: str | RowAction) -> RowAction | None:
    if isinstance(key, RowAction):
        return key
    try:
        return RowAction(key)
    except ValueError:
        return None
