"""Tests for the action dispatcher (3-lane control plane)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from open_orchestrator.core import control_plane_actions as cpa
from open_orchestrator.core.control_plane_actions import (
    ActionResult,
    ControlPlaneActions,
    ControlPlaneRuntime,
)
from open_orchestrator.core.merge import MergeError
from open_orchestrator.core.worktree import WorktreeNotFoundError
from open_orchestrator.models.control_plane import ControlPlaneRow, RowAction, SectionKind


def _row(section: SectionKind, *actions: RowAction, **meta: str) -> ControlPlaneRow:
    return ControlPlaneRow(
        id=f"r:{section.value}",
        section=section,
        name="wt",
        summary="x",
        actions=tuple(actions),
        meta=meta,
    )


@pytest.mark.asyncio
async def test_resolve_returns_none_when_action_not_offered() -> None:
    runtime = ControlPlaneRuntime(repo_root="/tmp")
    actions = ControlPlaneActions(runtime)
    row = _row(SectionKind.READY_TO_SHIP, RowAction.SHIP)
    assert actions.resolve(row, RowAction.FIX) is None
    assert actions.resolve(row, "z") is None


@pytest.mark.asyncio
async def test_dispatch_unknown_action_returns_friendly_error() -> None:
    runtime = ControlPlaneRuntime(repo_root="/tmp")
    actions = ControlPlaneActions(runtime)
    row = _row(SectionKind.READY_TO_SHIP, RowAction.SHIP)
    result = await actions.dispatch(row, RowAction.FIX)
    assert result.ok is False
    assert "No action" in result.message


@pytest.mark.asyncio
async def test_attach_uses_backend_when_provided() -> None:
    called = {}

    async def fake_backend(wt: str) -> ActionResult:
        called["wt"] = wt
        return ActionResult(ok=True, message="attached", handoff=True)

    runtime = ControlPlaneRuntime(repo_root="/tmp", backend_attach=fake_backend)
    actions = ControlPlaneActions(runtime)
    row = _row(SectionKind.IN_FLIGHT, RowAction.ATTACH, worktree="wt7")
    result = await actions.dispatch(row, RowAction.ATTACH)
    assert called == {"wt": "wt7"}
    assert result.handoff is True


@pytest.mark.asyncio
async def test_handler_exception_becomes_action_error() -> None:
    async def bad(row, runtime):
        raise RuntimeError("boom")

    runtime = ControlPlaneRuntime(repo_root="/tmp")
    actions = ControlPlaneActions(
        runtime,
        table={(SectionKind.NEEDS_YOU, RowAction.FIX): bad},
    )
    row = _row(SectionKind.NEEDS_YOU, RowAction.FIX)
    result = await actions.dispatch(row, RowAction.FIX)
    assert result.ok is False
    assert "action error" in result.message


@pytest.mark.asyncio
async def test_ship_invokes_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ship goes through ``owt ship --yes`` — we monkeypatch the launcher."""
    captured: dict[str, list[str]] = {}

    async def fake_launch(*cmd, **kwargs):  # noqa: ANN001, ANN003
        captured["cmd"] = list(cmd)
        proc = AsyncMock()
        proc.communicate = AsyncMock(return_value=(b"ok\n", b""))
        proc.returncode = 0
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_launch)
    runtime = ControlPlaneRuntime(repo_root="/tmp")
    actions = ControlPlaneActions(runtime)
    row = _row(SectionKind.READY_TO_SHIP, RowAction.SHIP, worktree="wt-feat")
    result = await actions.dispatch(row, RowAction.SHIP)
    assert result.ok
    assert captured["cmd"][:4] == ["owt", "ship", "wt-feat", "--yes"]


@pytest.mark.asyncio
async def test_resolve_accepts_string_key() -> None:
    runtime = ControlPlaneRuntime(repo_root="/tmp")
    actions = ControlPlaneActions(runtime)
    row = _row(SectionKind.READY_TO_SHIP, RowAction.SHIP)
    handler = actions.resolve(row, "s")
    assert handler is not None
    assert handler is cpa.action_ship


# ── start work (n) ─────────────────────────────────────────────────────


def test_build_start_args_single() -> None:
    assert cpa.build_start_args("add auth", "single") == ["new", "add auth", "--yes"]


def test_build_start_args_workflow() -> None:
    assert cpa.build_start_args("ship the dashboard", "workflow") == [
        "new",
        "ship the dashboard",
        "--workflow",
        "--yes",
    ]


def test_build_start_args_unknown_mode() -> None:
    assert cpa.build_start_args("x", "nope") is None


@pytest.mark.asyncio
async def test_start_work_unknown_mode_returns_error() -> None:
    result = await cpa.start_work("x", "nope", "/tmp")
    assert result.ok is False
    assert "nope" in result.message


@pytest.mark.asyncio
async def test_start_work_single_invokes_owt_new(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, list[str]] = {}

    async def fake_launch(*cmd, **kwargs):  # noqa: ANN001, ANN003
        captured["cmd"] = list(cmd)
        proc = AsyncMock()
        proc.communicate = AsyncMock(return_value=(b"created\n", b""))
        proc.returncode = 0
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_launch)
    result = await cpa.start_work("add auth flow", "single", "/tmp")
    assert result.ok
    assert captured["cmd"][:4] == ["owt", "new", "add auth flow", "--yes"]


# ── diff review helpers ─────────────────────────────────────────────


class _FakeWorktree:
    def __init__(self, branch: str) -> None:
        self.branch = branch


class _FakeWtManager:
    def __init__(self, worktrees: dict[str, _FakeWorktree]) -> None:
        self._worktrees = worktrees

    def get(self, name: str) -> _FakeWorktree:
        if name not in self._worktrees:
            raise WorktreeNotFoundError(name)
        return self._worktrees[name]


class _FakeMergeManager:
    def __init__(self, worktrees: dict[str, _FakeWorktree], base: str = "main") -> None:
        self.wt_manager = _FakeWtManager(worktrees)
        self._base = base

    def get_base_branch(self, worktree_branch: str) -> str:
        return self._base


def test_resolve_diff_refs_worktree_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeMergeManager({"wt-auth": _FakeWorktree("feat/auth")})
    monkeypatch.setattr(cpa, "MergeManager", lambda repo_path=None: fake)
    base, branch = cpa.resolve_diff_refs("/tmp/repo", "wt-auth")
    assert (base, branch) == ("main", "feat/auth")


def test_resolve_diff_refs_branch_mode_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeMergeManager({})
    monkeypatch.setattr(cpa, "MergeManager", lambda repo_path=None: fake)
    base, branch = cpa.resolve_diff_refs("/tmp/repo", "feat/orphan")
    assert (base, branch) == ("main", "feat/orphan")


def test_resolve_diff_refs_no_base_raises_value_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class _RaisingMergeManager(_FakeMergeManager):
        def get_base_branch(self, worktree_branch: str) -> str:
            raise MergeError("no base branch")

    fake = _RaisingMergeManager({"wt-auth": _FakeWorktree("feat/auth")})
    monkeypatch.setattr(cpa, "MergeManager", lambda repo_path=None: fake)
    with pytest.raises(ValueError, match="no base branch"):
        cpa.resolve_diff_refs("/tmp/repo", "wt-auth")


def test_build_diff_args_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cpa, "resolve_binary", lambda name: f"/usr/bin/{name}")
    args = cpa.build_diff_args("/tmp/repo", "main", "feat/auth")
    assert args == ["/usr/bin/git", "-C", "/tmp/repo", "diff", "main...feat/auth"]


def test_has_diff_true_when_git_diff_quiet_nonzero(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Proc:
        returncode = 1

    monkeypatch.setattr(cpa.subprocess, "run", lambda *a, **k: _Proc())
    assert cpa.has_diff("/tmp/repo", "main", "feat/auth") is True


def test_has_diff_false_when_git_diff_quiet_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Proc:
        returncode = 0

    monkeypatch.setattr(cpa.subprocess, "run", lambda *a, **k: _Proc())
    assert cpa.has_diff("/tmp/repo", "main", "feat/auth") is False
