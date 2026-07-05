"""Sprint 024: tests for the Textual control plane view (Pilot-driven)."""

from __future__ import annotations

import contextlib

import pytest

from open_orchestrator.core import control_plane_view as cpv
from open_orchestrator.core.control_plane_actions import ActionResult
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
async def test_focus_resolves_past_leading_empty_sections(tmp_path) -> None:  # noqa: ANN001
    """Regression: when NEEDS_YOU/READY_TO_SHIP are empty and only IN_FLIGHT
    has rows, _focus previously reset to _Focus() (section=0 == NEEDS_YOU),
    which is still empty — _current_row() kept returning None forever even
    though the UI visually highlighted the first IN_FLIGHT row. Every row
    action (attach, delete, ...) silently no-op'd as a result.
    """
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._sections[SectionKind.IN_FLIGHT] = [
            ControlPlaneRow(
                id="inflight:x",
                section=SectionKind.IN_FLIGHT,
                name="wt",
                summary="working",
                actions=(RowAction.ATTACH, RowAction.DELETE),
                meta={"worktree": "wt"},
            )
        ]
        app._render_sections()
        await pilot.pause()

        row = app._current_row()
        assert row is not None
        assert row.name == "wt"
        assert app._focus.section == SECTION_ORDER.index(SectionKind.IN_FLIGHT)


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
            # count("\n") + 1, not splitlines(): a trailing blank spacer line
            # (Text("") appended after the last row) is a real rendered row,
            # but str.splitlines() silently drops a trailing empty element.
            expected_height = widget.render().plain.count("\n") + 1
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
async def test_body_scroll_reaches_overflowing_rows(tmp_path) -> None:  # noqa: ANN001
    """Regression: an intermediate Vertical() wrapper inside VerticalScroll(id="body")
    broke virtual-size calculation for height:auto descendants in this Textual
    version — sections measured their own height correctly, but the scroll
    container never learned its content grew, so #body reported no overflow
    and rows past the viewport were unreachable by any amount of scrolling.
    """
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test(size=(110, 8)) as pilot:  # deliberately shorter than the content
        await pilot.pause()
        app._sections[SectionKind.IN_FLIGHT] = [
            ControlPlaneRow(
                id=f"inflight:{i}",
                section=SectionKind.IN_FLIGHT,
                name=f"wt-{i}",
                summary="working",
                actions=(RowAction.ATTACH,),
                meta={"worktree": f"wt-{i}"},
            )
            for i in range(10)
        ]
        app._render_sections()
        await pilot.pause()

        body = app.query_one("#body")
        total_widget_height = sum(w.size.height for w in app.query(SectionWidget) if "empty" not in w.classes)
        assert total_widget_height > body.size.height, "test setup should overflow the viewport"
        assert body.virtual_size.height >= total_widget_height
        assert body.max_scroll_y > 0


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
        assert "›" in text
        assert "●" in text
        assert "[s]" in text


def test_render_no_reverse_video_uses_background_tint() -> None:
    """Focus must never rely on reverse-video — a subtle bg tint instead."""
    set_active_palette("dark")
    widget = SectionWidget(SectionKind.READY_TO_SHIP)
    row = ControlPlaneRow(id="x", section=SectionKind.READY_TO_SHIP, name="wt", summary="+2 commits", actions=(RowAction.SHIP,))
    widget.update_rows([row], focused_row=0)
    rendered = widget.render()

    focused_line_start = rendered.plain.index("\n") + 1
    focused_spans = [s for s in rendered.spans if s.start >= focused_line_start]
    assert focused_spans, "expected styled spans on the focused row"
    for span in focused_spans:
        style = str(span.style)
        assert "reverse" not in style
        assert f"on {DARK_PALETTE.surface_6dp}" in style


def test_render_name_truncation() -> None:
    widget = SectionWidget(SectionKind.READY_TO_SHIP)
    row = ControlPlaneRow(
        id="x",
        section=SectionKind.READY_TO_SHIP,
        name="a-very-long-worktree-name-indeed",
        summary="+1 commits",
        actions=(),
    )
    widget.update_rows([row], focused_row=-1)
    text = widget.render().plain
    assert "a-very-long-worktree-na…" in text
    assert "a-very-long-worktree-name-indeed" not in text


def test_render_provider_label_is_dim() -> None:
    set_active_palette("dark")
    widget = SectionWidget(SectionKind.IN_FLIGHT)
    row = ControlPlaneRow(
        id="x",
        section=SectionKind.IN_FLIGHT,
        name="wt",
        summary="doing things",
        actions=(),
        meta={"tool": "droid"},
    )
    widget.update_rows([row], focused_row=-1)
    rendered = widget.render()
    assert "· droid" in rendered.plain
    provider_spans = [s for s in rendered.spans if rendered.plain[s.start : s.end].strip().startswith("· droid")]
    assert provider_spans
    assert all(DARK_PALETTE.text_disabled in str(s.style) for s in provider_spans)


def test_render_blocked_status_gets_amber_dot() -> None:
    set_active_palette("dark")
    widget = SectionWidget(SectionKind.NEEDS_YOU)
    row = ControlPlaneRow(
        id="x",
        section=SectionKind.NEEDS_YOU,
        name="wt",
        summary="blocked",
        actions=(RowAction.ATTACH,),
        meta={"status": "blocked"},
    )
    widget.update_rows([row], focused_row=-1)
    rendered = widget.render()
    dot_index = rendered.plain.index("●")
    dot_span = next(s for s in rendered.spans if s.start <= dot_index < s.end)
    assert DARK_PALETTE.status_blocked in str(dot_span.style)


@pytest.mark.parametrize("palette_name", ["dark-ansi", "light-ansi"])
def test_render_ansi_palette_does_not_crash(palette_name: str) -> None:
    """ANSI palettes hold Rich color names — render must not raise, and
    focus must fall back to bold weight (no 'on default' background)."""
    set_active_palette(palette_name)
    widget = SectionWidget(SectionKind.READY_TO_SHIP)
    row = ControlPlaneRow(id="x", section=SectionKind.READY_TO_SHIP, name="wt", summary="+2 commits", actions=(RowAction.SHIP,))
    widget.update_rows([row], focused_row=0)
    rendered = widget.render()

    focused_line_start = rendered.plain.index("\n") + 1
    focused_spans = [s for s in rendered.spans if s.start >= focused_line_start]
    assert focused_spans
    for span in focused_spans:
        style = str(span.style)
        assert "on default" not in style
        assert "bold" in style


@pytest.mark.asyncio
async def test_header_shows_all_three_lane_counts(tmp_path) -> None:  # noqa: ANN001
    set_active_palette("dark")
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._sections[SectionKind.NEEDS_YOU] = [
            ControlPlaneRow(id="n", section=SectionKind.NEEDS_YOU, name="wt", summary="s", actions=())
        ]
        _seed_ready_to_ship_row(app, RowAction.SHIP)
        header_text = app._build_header().plain
        assert "needs you" in header_text
        assert "ready" in header_text
        assert "in flight" in header_text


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
# Attach: must suspend + inherit stdio (tmux/herdr need a real tty)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_attach_key_suspends_and_runs_owt_attach(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    """Regression: attach previously ran through the piped async dispatch path,
    so tmux/herdr's attach step had no controlling tty and failed outright —
    pressing 'a' appeared to do nothing. It must suspend the cockpit and hand
    the child process the real tty, same shape as diff review.
    """
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        _seed_ready_to_ship_row(app, RowAction.ATTACH, worktree="wt-attach")

        captured: dict[str, object] = {}
        monkeypatch.setattr(app, "suspend", _recording_suspend(captured))
        monkeypatch.setattr(cpv.subprocess, "run", lambda args, **kw: captured.__setitem__("args", args))

        await pilot.press("a")
        await pilot.pause()

    assert captured.get("suspended") is True
    assert captured["args"] == ["owt", "attach", "wt-attach"]


@pytest.mark.asyncio
async def test_attach_toasts_when_suspend_unsupported(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        _seed_ready_to_ship_row(app, RowAction.ATTACH, worktree="wt-attach")

        def _raise_suspend():
            raise RuntimeError("suspend not supported")

        monkeypatch.setattr(app, "suspend", _raise_suspend)
        await pilot.press("a")
        await pilot.pause()

        toast = app.query_one("#toast", cpv.Static)
        assert "attach unavailable" in str(toast.render())


# ---------------------------------------------------------------------------
# Delete: destructive — must confirm before dispatching
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_key_does_not_dispatch_before_confirm(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        _seed_ready_to_ship_row(app, RowAction.SHIP, RowAction.DELETE)

        dispatched: list[RowAction] = []

        async def fake_dispatch(row, action):  # noqa: ANN001
            dispatched.append(action)
            return ActionResult(ok=True, message="deleted")

        monkeypatch.setattr(app._actions, "dispatch", fake_dispatch)

        await pilot.press("x")
        await pilot.pause()
        assert dispatched == []  # modal is up, nothing dispatched yet


@pytest.mark.asyncio
async def test_delete_key_declined_does_not_dispatch(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        _seed_ready_to_ship_row(app, RowAction.SHIP, RowAction.DELETE)

        dispatched: list[RowAction] = []

        async def fake_dispatch(row, action):  # noqa: ANN001
            dispatched.append(action)
            return ActionResult(ok=True, message="deleted")

        monkeypatch.setattr(app._actions, "dispatch", fake_dispatch)

        await pilot.press("x")
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()

        assert dispatched == []


@pytest.mark.asyncio
async def test_delete_key_confirmed_dispatches_delete(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    app = ControlPlaneApp(repo_root=tmp_path, refresh_seconds=999)
    async with app.run_test() as pilot:
        await pilot.pause()
        _seed_ready_to_ship_row(app, RowAction.SHIP, RowAction.DELETE)

        dispatched: list[RowAction] = []

        async def fake_dispatch(row, action):  # noqa: ANN001
            dispatched.append(action)
            return ActionResult(ok=True, message="deleted")

        monkeypatch.setattr(app._actions, "dispatch", fake_dispatch)

        await pilot.press("x")
        await pilot.pause()
        await pilot.press("y")
        await pilot.pause()

        assert dispatched == [RowAction.DELETE]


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
