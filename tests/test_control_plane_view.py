"""Sprint 024: tests for the Textual control plane view (Pilot-driven)."""

from __future__ import annotations

import contextlib

import pytest

from open_orchestrator.core import control_plane_view as cpv
from open_orchestrator.core.control_plane_view import (
    SECTION_ORDER,
    ControlPlaneApp,
    SectionWidget,
)
from open_orchestrator.models.control_plane import ControlPlaneRow, RowAction, SectionKind


def _recording_suspend(sink: dict[str, object]):  # noqa: ANN202
    """Fake ``App.suspend()`` that records it ran instead of touching a tty."""

    @contextlib.contextmanager
    def _suspend():  # noqa: ANN202
        sink["suspended"] = True
        yield

    return _suspend


def _seed_ready_to_ship_row(app: ControlPlaneApp, *actions: RowAction, worktree: str = "wt") -> None:
    row = ControlPlaneRow(
        id=f"ship:{worktree}",
        section=SectionKind.READY_TO_SHIP,
        name=worktree,
        summary="+1 commits",
        actions=actions,
        meta={"worktree": worktree},
    )
    app._sections[SectionKind.READY_TO_SHIP] = [row]
    app._focus.section = SECTION_ORDER.index(SectionKind.READY_TO_SHIP)
    app._focus.row = 0


@pytest.fixture(autouse=True)
def _isolated_status_db(tmp_path, monkeypatch):  # noqa: ANN001
    """Point StatusTracker at a per-test SQLite file via OWT_DB_PATH.

    Without this, every test in the module reads from the user's shared
    ``~/.open-orchestrator/status.db`` and inherits whatever leftover
    worktree rows happen to be there (the empty-section invariant breaks
    the moment a real ``owt new`` has ever run on the developer machine).
    """
    monkeypatch.setenv("OWT_DB_PATH", str(tmp_path / "status.db"))


@pytest.mark.asyncio
async def test_view_mounts_one_widget_per_section(tmp_path) -> None:  # noqa: ANN001
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        del pilot
        widgets = list(app.query(SectionWidget))
        assert {w.kind for w in widgets} == set(SectionKind)


@pytest.mark.asyncio
async def test_empty_section_gets_empty_class(tmp_path) -> None:  # noqa: ANN001
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        widgets = {w.kind: w for w in app.query(SectionWidget)}
        # With no worktrees, all sections are empty
        for w in widgets.values():
            assert "empty" in w.classes or len(w.rows) == 0


@pytest.mark.asyncio
async def test_render_focus_marker(tmp_path) -> None:  # noqa: ANN001
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        widget = SectionWidget(SectionKind.READY_TO_SHIP)
        await pilot.pause()
        row = ControlPlaneRow(
            id="x",
            section=SectionKind.READY_TO_SHIP,
            name="wt",
            summary="+2 commits",
            actions=(RowAction.SHIP,),
        )
        widget.update_rows([row], focused_row=0)
        rendered = widget.render()
        text = rendered.plain
        assert "▶" in text
        assert "[s]" in text


@pytest.mark.asyncio
async def test_navigation_keys(tmp_path) -> None:  # noqa: ANN001
    """Up / Down should not error when there are no rows."""
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.press("down")
        await pilot.press("up")
        # No assertion needed — absence of exception is the test


@pytest.mark.asyncio
async def test_footer_shows_nav_new_quit_when_no_rows(tmp_path) -> None:  # noqa: ANN001
    """With nothing focused, the footer always offers nav / new / quit."""
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        footer = app._build_footer()
        assert "nav" in footer
        assert "new" in footer
        assert "quit" in footer
        # No row focused → no row-action verbs.
        assert "ship" not in footer


@pytest.mark.asyncio
async def test_footer_reflects_focused_row_actions(tmp_path) -> None:  # noqa: ANN001
    """The footer lists exactly the focused row's actions, and nothing else."""
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        row = ControlPlaneRow(
            id="x",
            section=SectionKind.READY_TO_SHIP,
            name="wt",
            summary="+2 commits",
            actions=(RowAction.SHIP, RowAction.MERGE),
        )
        app._sections[SectionKind.READY_TO_SHIP] = [row]
        app._focus.section = SECTION_ORDER.index(SectionKind.READY_TO_SHIP)
        app._focus.row = 0
        footer = app._build_footer()
        assert "ship" in footer
        assert "merge" in footer
        # Actions not on the row must not appear.
        assert "fix" not in footer
        assert "dismiss" not in footer


@pytest.mark.asyncio
async def test_footer_shows_diff_for_ready_row(tmp_path) -> None:  # noqa: ANN001
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        _seed_ready_to_ship_row(app, RowAction.SHIP, RowAction.DIFF, RowAction.ATTACH)
        footer = app._build_footer()
        assert "diff" in footer


@pytest.mark.asyncio
async def test_diff_key_suspends_and_runs_git(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    """Pressing ``d`` on a diffable row suspends the app and shells to git."""
    monkeypatch.setattr(cpv, "resolve_diff_refs", lambda repo_root, wt: ("main", "feat/x"))
    monkeypatch.setattr(cpv, "has_diff", lambda repo_root, base, branch: True)
    monkeypatch.setattr(
        cpv,
        "build_diff_args",
        lambda repo_root, base, branch: ["git", "-C", repo_root, "diff", f"{base}...{branch}"],
    )

    captured: dict[str, object] = {}
    monkeypatch.setattr(cpv.subprocess, "run", lambda args, **kw: captured.__setitem__("args", args))

    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        _seed_ready_to_ship_row(app, RowAction.SHIP, RowAction.DIFF, RowAction.ATTACH)
        monkeypatch.setattr(app, "suspend", _recording_suspend(captured))
        await pilot.press("d")
        await pilot.pause()

    assert captured.get("suspended") is True
    assert captured["args"] == ["git", "-C", str(tmp_path.resolve()), "diff", "main...feat/x"]


@pytest.mark.asyncio
async def test_diff_key_toasts_when_no_diff(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    """No diff between base and branch — never suspend, just toast."""
    monkeypatch.setattr(cpv, "resolve_diff_refs", lambda repo_root, wt: ("main", "feat/x"))
    monkeypatch.setattr(cpv, "has_diff", lambda repo_root, base, branch: False)

    called: dict[str, object] = {"run": False, "suspended": False}
    monkeypatch.setattr(cpv.subprocess, "run", lambda *a, **k: called.__setitem__("run", True))

    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        _seed_ready_to_ship_row(app, RowAction.SHIP, RowAction.DIFF, RowAction.ATTACH)
        monkeypatch.setattr(app, "suspend", _recording_suspend(called))
        await pilot.press("d")
        await pilot.pause()

    assert called["run"] is False
    assert called["suspended"] is False


@pytest.mark.asyncio
async def test_diff_key_toasts_when_refs_unresolvable(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    """Detached HEAD / no base branch — friendly toast, never suspend."""

    def _raise(repo_root: str, wt: str) -> tuple[str, str]:
        raise ValueError("Could not determine base branch for 'feat/x'.")

    monkeypatch.setattr(cpv, "resolve_diff_refs", _raise)
    called: dict[str, object] = {"suspended": False}

    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        _seed_ready_to_ship_row(app, RowAction.SHIP, RowAction.DIFF, RowAction.ATTACH)
        monkeypatch.setattr(app, "suspend", _recording_suspend(called))
        await pilot.press("d")
        await pilot.pause()

    assert called["suspended"] is False
