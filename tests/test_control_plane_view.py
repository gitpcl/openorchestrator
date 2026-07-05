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
from open_orchestrator.core.modals import ConfirmModal, InputModal, SearchableSelectModal, SelectOption
from open_orchestrator.core.theme import DARK_PALETTE, LIGHT_PALETTE, reset_detection_cache, set_active_palette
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


@pytest.fixture(autouse=True)
def _reset_active_palette():  # noqa: ANN201
    """set_active_palette mutates process-wide state — restore dark after each test."""
    yield
    reset_detection_cache()
    set_active_palette("dark")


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
async def test_board_has_nonzero_height(tmp_path) -> None:  # noqa: ANN001
    """Regression: sections must not collapse to height 0 once rows exist.

    A ``layout: vertical`` rule on a childless render()-based Static makes
    Textual auto-size the widget from its children (there are none) instead
    of its rendered content, collapsing every section to height 0 even with
    rows loaded — the board rendered nothing while claiming N rows in the
    header.
    """
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.pause()
        app._sections[SectionKind.NEEDS_YOU] = [
            ControlPlaneRow(
                id="needs:x",
                section=SectionKind.NEEDS_YOU,
                name="wt-a",
                summary="blocked",
                actions=(RowAction.FIX,),
                meta={"worktree": "wt-a"},
            )
        ]
        app._sections[SectionKind.READY_TO_SHIP] = [
            ControlPlaneRow(
                id="ship:x",
                section=SectionKind.READY_TO_SHIP,
                name="wt-b",
                summary="+2 commits",
                actions=(RowAction.SHIP,),
                meta={"worktree": "wt-b"},
            )
        ]
        app._sections[SectionKind.IN_FLIGHT] = [
            ControlPlaneRow(
                id="inflight:x",
                section=SectionKind.IN_FLIGHT,
                name="wt-c",
                summary="working",
                actions=(RowAction.ATTACH,),
                meta={"worktree": "wt-c"},
            )
        ]
        app._render_sections()
        await pilot.pause()

        widgets = {w.kind: w for w in app.query(SectionWidget)}
        for kind in SectionKind:
            widget = widgets[kind]
            expected_height = len(widget.render().plain.splitlines())
            assert expected_height > 0
            assert widget.size.height == expected_height, f"{kind} collapsed to height {widget.size.height}"

        assert app.query_one("#body").size.height > 0


@pytest.mark.asyncio
async def test_section_height_grows_with_rows(tmp_path) -> None:  # noqa: ANN001
    """Regression: update_rows() must trigger a real relayout, not a stale one."""
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.pause()
        widget = next(w for w in app.query(SectionWidget) if w.kind == SectionKind.READY_TO_SHIP)

        def _row(name: str) -> ControlPlaneRow:
            return ControlPlaneRow(
                id=f"ship:{name}",
                section=SectionKind.READY_TO_SHIP,
                name=name,
                summary="+1 commits",
                actions=(RowAction.SHIP,),
                meta={"worktree": name},
            )

        widget.update_rows([_row("wt-a")], focused_row=0)
        await pilot.pause()
        height_one = widget.size.height

        widget.update_rows([_row("wt-a"), _row("wt-b"), _row("wt-c")], focused_row=0)
        await pilot.pause()
        height_three = widget.size.height

        assert height_three > height_one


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


# ---------------------------------------------------------------------------
# Theming (Phase 2): the app + modals must render with the active ThemePalette
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_app_activates_owt_dark_theme(tmp_path) -> None:  # noqa: ANN001
    set_active_palette("dark")
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.theme == "owt-dark"


@pytest.mark.asyncio
async def test_app_activates_owt_light_theme(tmp_path) -> None:  # noqa: ANN001
    set_active_palette("light")
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.theme == "owt-light"


@pytest.mark.asyncio
async def test_app_activates_ansi_dark_theme_for_ansi_palette(tmp_path) -> None:  # noqa: ANN001
    set_active_palette("dark-ansi")
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.theme == "ansi-dark"


@pytest.mark.asyncio
async def test_app_activates_ansi_light_theme_for_ansi_palette(tmp_path) -> None:  # noqa: ANN001
    set_active_palette("light-ansi")
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.theme == "ansi-light"


@pytest.mark.asyncio
async def test_input_modal_matches_palette_after_theming(tmp_path) -> None:  # noqa: ANN001
    """InputModal's $surface / $accent must resolve to the active palette."""
    set_active_palette("dark")
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.push_screen(InputModal("prompt"))
        await pilot.pause()
        dialog = app.screen.query_one("#input-dialog")
        assert dialog.styles.background.hex == DARK_PALETTE.surface_1dp
        _border_style, border_color = app.screen.query_one("#modal-input").styles.border_left
        assert border_color.hex == DARK_PALETTE.status_completed


@pytest.mark.asyncio
async def test_confirm_modal_matches_palette_after_theming(tmp_path) -> None:  # noqa: ANN001
    set_active_palette("dark")
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.push_screen(ConfirmModal("sure?"))
        await pilot.pause()
        dialog = app.screen.query_one("#confirm-dialog")
        assert dialog.styles.background.hex == DARK_PALETTE.surface_1dp


@pytest.mark.asyncio
async def test_select_modal_matches_palette_after_theming(tmp_path) -> None:  # noqa: ANN001
    """SearchableSelectModal's dialog bg and highlighted-row boost must match."""
    set_active_palette("dark")
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        options = [SelectOption(value="a", label="Option A")]
        app.push_screen(SearchableSelectModal("pick", options))
        await pilot.pause()
        dialog = app.screen.query_one("#select-dialog")
        assert dialog.styles.background.hex == DARK_PALETTE.surface_1dp
        highlighted = app.screen.query_one(".select-item.highlighted")
        assert highlighted.styles.background.hex == DARK_PALETTE.surface_12dp


@pytest.mark.asyncio
async def test_modal_matches_palette_under_light_theme(tmp_path) -> None:  # noqa: ANN001
    set_active_palette("light")
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.push_screen(ConfirmModal("sure?"))
        await pilot.pause()
        dialog = app.screen.query_one("#confirm-dialog")
        assert dialog.styles.background.hex == LIGHT_PALETTE.surface_1dp
