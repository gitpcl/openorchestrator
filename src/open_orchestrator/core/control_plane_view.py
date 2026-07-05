"""Textual screen rendering the control-plane.

Layout:

    ┌─────────────────────────────────────────────────────────┐
    │ HEADER (project + row counts)                           │
    ├─────────────────────────────────────────────────────────┤
    │ NEEDS YOU       (hidden when empty)                     │
    │   row …                                                 │
    │ READY TO SHIP                                           │
    │   row …                                                 │
    │ IN FLIGHT                                               │
    │   row …                                                 │
    ├─────────────────────────────────────────────────────────┤
    │ FOOTER (hotkey strip + toast slot)                      │
    └─────────────────────────────────────────────────────────┘

The view is intentionally dumb: it asks
``open_orchestrator.core.control_plane_sections`` for rows and asks
``open_orchestrator.core.control_plane_actions.ControlPlaneActions`` to
dispatch keys. No business logic lives here.
"""

from __future__ import annotations

import asyncio
import logging
import shlex
import subprocess  # noqa: S404 — used with argv lists only, never shell=True
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path

from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, VerticalScroll
from textual.widgets import Static

from open_orchestrator.core.control_plane_actions import (
    ActionResult,
    ControlPlaneActions,
    ControlPlaneRuntime,
    build_diff_args,
    build_start_args,
    has_diff,
    resolve_diff_refs,
    start_work,
)
from open_orchestrator.core.control_plane_sections import build_all_sections
from open_orchestrator.core.modals import (
    ConfirmModal,
    InputModal,
    SearchableSelectModal,
    SelectOption,
)
from open_orchestrator.core.status import StatusTracker, runtime_status_config
from open_orchestrator.core.theme import ThemePalette, get_active_palette, to_textual_theme
from open_orchestrator.models.control_plane import (
    ControlPlaneRow,
    RowAction,
    SectionKind,
)
from open_orchestrator.models.status import WorktreeAIStatus

logger = logging.getLogger(__name__)

REFRESH_SECONDS = 2.0

SECTION_TITLES: dict[SectionKind, str] = {
    SectionKind.NEEDS_YOU: "NEEDS YOU",
    SectionKind.READY_TO_SHIP: "READY TO SHIP",
    SectionKind.IN_FLIGHT: "IN FLIGHT",
}

# Order is the priority order — top-to-bottom.
SECTION_ORDER: tuple[SectionKind, ...] = (
    SectionKind.NEEDS_YOU,
    SectionKind.READY_TO_SHIP,
    SectionKind.IN_FLIGHT,
)

_BLOCKED_STATUSES = frozenset({"blocked", "waiting"})
_ERROR_STATUSES = frozenset({"error", "conflict"})


def _lane_color(kind: SectionKind, palette: ThemePalette) -> str:
    return {
        SectionKind.NEEDS_YOU: palette.status_error,
        SectionKind.READY_TO_SHIP: palette.status_working,
        SectionKind.IN_FLIGHT: palette.status_completed,
    }[kind]


def _dot_color(row: ControlPlaneRow, lane_color: str, palette: ThemePalette) -> str:
    status = row.meta.get("status", "")
    if status in _BLOCKED_STATUSES:
        return palette.status_blocked
    if status in _ERROR_STATUSES:
        return palette.status_error
    return lane_color


def _line_style(base: str, *, focused: bool, palette: ThemePalette) -> str:
    """Compose a column's base style with the row's focus treatment.

    Hex palettes get a subtle background tint (no reverse-video). ANSI
    palettes can't tint a background they don't control (surfaces are the
    Rich name ``"default"``), so focus there is carried by weight instead.
    """
    if not focused:
        return base
    if palette.is_ansi:
        return f"{base} bold".strip()
    return f"{base} on {palette.surface_6dp}".strip()


@dataclass
class _Focus:
    """Index pair (section_index, row_index) for keyboard focus."""

    section: int = 0
    row: int = 0


class SectionWidget(Static):
    """A single section header + list of rows."""

    DEFAULT_CSS = """
    SectionWidget {
        width: 1fr;
        height: auto;
        padding: 0 1;
    }
    SectionWidget.empty {
        display: none;
    }
    """

    def __init__(self, kind: SectionKind, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.kind = kind
        self._rows: list[ControlPlaneRow] = []
        self._focused_row: int = -1

    def update_rows(self, rows: list[ControlPlaneRow], *, focused_row: int = -1) -> None:
        self._rows = rows
        self._focused_row = focused_row
        if not rows:
            self.add_class("empty")
        else:
            self.remove_class("empty")
        self.refresh(layout=True)

    def render(self) -> Text:
        # A trailing blank line (not a CSS margin) puts space between lanes.
        # VerticalScroll's virtual-size calculation in this Textual version
        # doesn't account for child margin, so a margin-based gap silently
        # clips trailing rows out of view with no way to scroll to them —
        # folding the gap into the widget's own measured content is the
        # only spacing mechanism that plays nicely with height: auto.
        palette = get_active_palette()
        lane_color = _lane_color(self.kind, palette)
        lines: list[Text] = [self._title_line(lane_color)]
        for i, row in enumerate(self._rows):
            lines.append(self._row_line(row, focused=i == self._focused_row, lane_color=lane_color, palette=palette))
        if self._rows:
            lines.append(Text(""))
        return Text("\n").join(lines)

    def _title_line(self, lane_color: str) -> Text:
        title = SECTION_TITLES[self.kind]
        count = len(self._rows)
        width = self.content_size.width or 80
        prefix = f"{title}  {count}  "
        rule = "─" * max(0, width - len(prefix))
        text = Text(title, style=f"bold {lane_color}")
        text.append(f"  {count}  ", style=lane_color)
        text.append(rule, style=f"dim {lane_color}")
        return text

    def _row_line(
        self,
        row: ControlPlaneRow,
        *,
        focused: bool,
        lane_color: str,
        palette: ThemePalette,
    ) -> Text:
        style = partial(_line_style, focused=focused, palette=palette)
        name = row.name if len(row.name) <= 23 else f"{row.name[:23]}…"
        provider = row.meta.get("tool", "")
        elapsed = row.meta.get("elapsed", "")
        verbs = " ".join(f"[{a.value}]" for a in row.actions)

        text = Text()
        text.append("› " if focused else "  ", style=style(f"bold {palette.status_completed}"))
        text.append("● ", style=style(_dot_color(row, lane_color, palette)))
        text.append(f"{name:<24} ", style=style(f"bold {palette.text_primary}"))
        text.append(f"{'· ' + provider if provider else '':<11} ", style=style(palette.text_disabled))
        text.append(row.summary, style=style(palette.text_primary if focused else palette.text_secondary))
        if elapsed:
            text.append(f"  {elapsed}", style=style(palette.text_disabled))
        if verbs:
            text.append(f"   {verbs}", style=style(lane_color if focused else palette.text_disabled))
        return text

    @property
    def rows(self) -> list[ControlPlaneRow]:
        return self._rows


class ControlPlaneApp(App[None]):
    """Textual app that renders the control plane — the cockpit front door."""

    CSS = """
    Screen { layout: vertical; background: $background; }
    #header { dock: top; height: 1; background: $panel; color: $text; text-style: bold; padding: 0 1; }
    #body { width: 1fr; height: 1fr; overflow-y: auto; padding: 1 1 0 1; }
    #footer { dock: bottom; height: 1; background: $panel; color: $text-muted; padding: 0 1; }
    #toast { dock: bottom; height: 1; background: $panel; color: $text; padding: 0 1; display: none; }
    #toast.visible { display: block; }
    """

    BINDINGS = [
        Binding("up", "focus_prev", "Prev", show=False),
        Binding("down", "focus_next", "Next", show=False),
        Binding("j", "focus_next", "Next", show=False),
        Binding("k", "focus_prev", "Prev", show=False),
        Binding("n", "new", "New", show=False),
        Binding("s", "dispatch('s')", "Ship", show=False),
        Binding("d", "dispatch('d')", "Diff", show=False),
        Binding("a", "dispatch('a')", "Attach", show=False),
        Binding("f", "dispatch('f')", "Fix", show=False),
        Binding("m", "dispatch('m')", "Merge", show=False),
        Binding("x", "dispatch('x')", "Delete", show=False),
        Binding("q", "quit", "Quit", show=False),
    ]

    def __init__(
        self,
        *,
        repo_root: Path | None = None,
        refresh_seconds: float = REFRESH_SECONDS,
    ) -> None:
        super().__init__()
        self._repo_root = (repo_root or Path.cwd()).resolve()
        self._refresh_seconds = refresh_seconds
        self._tracker = StatusTracker(runtime_status_config(self._repo_root))
        self._sections: dict[SectionKind, list[ControlPlaneRow]] = {k: [] for k in SECTION_ORDER}
        self._section_widgets: dict[SectionKind, SectionWidget] = {}
        self._focus = _Focus()
        self._actions: ControlPlaneActions = ControlPlaneActions(
            ControlPlaneRuntime(repo_root=str(self._repo_root), backend_attach=self._attach_via_suspend)
        )
        # Transient state for the multi-step "start work" (n) flow.
        self._new_task: str = ""
        self._new_mode: str = ""
        # Usage line (computed once at mount; local-only signal).
        self._usage_line: str = ""

    # ── lifecycle ─────────────────────────────────────────────────────

    def compose(self) -> ComposeResult:
        yield Static(" CONTROL PLANE", id="header")
        # Sections mount directly into VerticalScroll — an intermediate
        # Vertical() wrapper here breaks virtual-size/scroll calculation
        # for height:auto descendants in this Textual version, silently
        # clipping trailing rows out of view with no way to scroll to them.
        with VerticalScroll(id="body"):
            for kind in SECTION_ORDER:
                widget = SectionWidget(kind, id=f"section-{kind.value}")
                self._section_widgets[kind] = widget
                yield widget
        with Container():
            yield Static("", id="toast")
            yield Static(self._build_footer(), id="footer")

    def on_mount(self) -> None:
        self._apply_theme()
        # Local-only usage signal: count this launch, then snapshot the
        # 30-day summary once so the header doesn't re-query every tick.
        self._tracker.record_usage("control_plane")
        counts = self._tracker.usage_counts(days=30)
        started = counts.get("new", 0)
        launches = counts.get("control_plane", 0)
        self._usage_line = f"30d: {started} started · {launches} launches"
        self.set_interval(self._refresh_seconds, self._tick)
        self.call_after_refresh(self._tick)

    def _apply_theme(self) -> None:
        """Register and activate the active ThemePalette as a Textual theme.

        Runs before the first tick so there's no stock-theme flash. ANSI
        palettes hold Rich color names, not hex, so they route to Textual's
        builtin ansi-passthrough theme instead of a converted Theme.
        """
        palette = get_active_palette()
        if palette.is_ansi:
            self.theme = palette.textual_theme  # "ansi-dark" / "ansi-light" — builtin
            return
        theme = to_textual_theme(palette)
        self.register_theme(theme)
        self.theme = theme.name

    def on_unmount(self) -> None:
        try:
            self._tracker.close()
        except Exception:  # noqa: BLE001
            logger.debug("Failed to close tracker", exc_info=True)

    # ── data refresh ─────────────────────────────────────────────────

    async def _tick(self) -> None:
        try:
            await asyncio.to_thread(self._rebuild_sections)
        except Exception:  # noqa: BLE001
            logger.debug("rebuild_sections failed", exc_info=True)
        self._update_header()
        self._render_sections()

    def _rebuild_sections(self) -> None:
        statuses = self._tracker.get_all_statuses()
        merge_queue = self._safe_merge_queue()
        conflicts = self._detect_conflicts(statuses)

        self._sections = build_all_sections(
            statuses=statuses,
            merge_queue=merge_queue,
            conflict_worktrees=conflicts,
        )

    def _safe_merge_queue(self) -> list[tuple[str, int, int]]:
        try:
            from open_orchestrator.core.merge import MergeManager

            mgr = MergeManager(self._repo_root)
            return mgr.plan_merge_order()
        except Exception:  # noqa: BLE001
            logger.debug("plan_merge_order failed", exc_info=True)
            return []

    def _detect_conflicts(self, statuses: list[WorktreeAIStatus]) -> list[str]:
        """Scan worktrees for in-progress merges (MERGE_HEAD / rebase-merge)."""
        conflicts: list[str] = []
        for s in statuses:
            if not s.worktree_path:
                continue
            wt_path = Path(s.worktree_path)
            if (wt_path / ".git" / "MERGE_HEAD").exists() or (wt_path / ".git" / "rebase-merge").exists():
                conflicts.append(s.worktree_name)
        return [c for c in conflicts if c]

    # ── render ────────────────────────────────────────────────────────

    def _update_header(self) -> None:
        try:
            header_widget = self.query_one("#header", Static)
        except Exception:  # noqa: BLE001
            return
        header_widget.update(self._build_header())

    def _build_header(self) -> Text:
        """Project name, a colored count per lane, then the clock + usage line."""
        palette = get_active_palette()
        dim = palette.text_disabled
        text = Text(f" {self._repo_root.name}", style=f"bold {palette.text_primary}")
        text.append("  ·  ", style=dim)
        lanes = ((SectionKind.NEEDS_YOU, "needs you"), (SectionKind.READY_TO_SHIP, "ready"), (SectionKind.IN_FLIGHT, "in flight"))
        for i, (kind, label) in enumerate(lanes):
            count = len(self._sections.get(kind, []))
            color = _lane_color(kind, palette) if count else dim
            text.append("   " if i else "", style=dim)
            text.append(f"● {count} {label}", style=color)
        usage = f" · {self._usage_line}" if self._usage_line else ""
        text.append("  ·  ", style=dim)
        text.append(f"{datetime.now().strftime('%H:%M:%S')}{usage}", style=dim)
        return text

    def _render_sections(self) -> None:
        all_rows = list(self._iter_rows())
        if not all_rows:
            self._focus = _Focus()
        else:
            current = self._current_row()
            if current is None:
                # _Focus() defaults to section=0 — if NEEDS_YOU (or READY_TO_SHIP)
                # is empty while a later section has rows, that reset is still
                # invalid and _current_row() would keep returning None forever.
                # _set_focus_from_global(0) walks section row-counts to land on
                # the first row that actually exists, wherever it is.
                self._set_focus_from_global(0)

        # Re-resolve which (section_index, row_index) corresponds to focus
        focused_idx = self._focused_global_index(all_rows)

        global_cursor = 0
        for _sec_idx, kind in enumerate(SECTION_ORDER):
            rows = self._sections.get(kind, [])
            widget = self._section_widgets.get(kind)
            if widget is None:
                continue
            inner_focus = -1
            if rows and global_cursor <= focused_idx < global_cursor + len(rows):
                inner_focus = focused_idx - global_cursor
            widget.update_rows(rows, focused_row=inner_focus)
            global_cursor += len(rows)
        self._update_footer()

    def _build_footer(self) -> str:
        """Footer hotkeys, tailored to the currently-focused row's actions.

        Always shows nav / new / quit; between them it lists only the verbs
        that actually apply to the focused row, so the UI teaches itself.
        """
        palette = get_active_palette()
        accent = palette.status_completed
        dim = palette.text_secondary
        sep = f"  [{palette.text_disabled}]·[/{palette.text_disabled}]  "

        def _key(key: str, label: str) -> str:
            return f"[bold {accent}]{key}[/bold {accent}] [{dim}]{label}[/{dim}]"

        parts = [_key("↑↓", "nav"), _key("n", "new")]
        row = self._current_row()
        if row is not None:
            for action in row.actions:
                parts.append(_key(action.value, action.label))
        parts.append(_key("q", "quit"))
        return sep.join(parts)

    def _update_footer(self) -> None:
        try:
            self.query_one("#footer", Static).update(self._build_footer())
        except Exception:  # noqa: BLE001
            logger.debug("footer update skipped", exc_info=True)

    def _iter_rows(self) -> list[ControlPlaneRow]:
        result: list[ControlPlaneRow] = []
        for kind in SECTION_ORDER:
            result.extend(self._sections.get(kind, []))
        return result

    def _current_row(self) -> ControlPlaneRow | None:
        rows = self._sections.get(SECTION_ORDER[self._focus.section], [])
        if 0 <= self._focus.row < len(rows):
            return rows[self._focus.row]
        return None

    def _focused_global_index(self, all_rows: list[ControlPlaneRow]) -> int:
        cursor = 0
        for sec_idx, kind in enumerate(SECTION_ORDER):
            rows = self._sections.get(kind, [])
            if sec_idx == self._focus.section:
                return cursor + min(self._focus.row, max(0, len(rows) - 1))
            cursor += len(rows)
        return 0

    # ── navigation ────────────────────────────────────────────────────

    def action_focus_next(self) -> None:
        all_rows = self._iter_rows()
        if not all_rows:
            return
        idx = self._focused_global_index(all_rows)
        idx = min(idx + 1, len(all_rows) - 1)
        self._set_focus_from_global(idx)
        self._render_sections()

    def action_focus_prev(self) -> None:
        all_rows = self._iter_rows()
        if not all_rows:
            return
        idx = self._focused_global_index(all_rows)
        idx = max(idx - 1, 0)
        self._set_focus_from_global(idx)
        self._render_sections()

    def _set_focus_from_global(self, idx: int) -> None:
        cursor = 0
        for sec_idx, kind in enumerate(SECTION_ORDER):
            rows = self._sections.get(kind, [])
            if cursor <= idx < cursor + len(rows):
                self._focus = _Focus(section=sec_idx, row=idx - cursor)
                return
            cursor += len(rows)
        self._focus = _Focus()

    # ── dispatch ──────────────────────────────────────────────────────

    async def action_dispatch(self, key: str) -> None:
        row = self._current_row()
        if row is None:
            self._show_toast(f"No row to act on for '{key}'", variant="warn")
            return
        try:
            action = RowAction(key)
        except ValueError:
            self._show_toast(f"Unknown action: {key}", variant="warn")
            return
        if action not in row.actions:
            self._show_toast(f"'{key}' not available on '{row.name}'", variant="warn")
            return

        if action is RowAction.DIFF:
            await self._review_diff(row)
            return
        if action is RowAction.DELETE:
            self._confirm_delete(row)
            return

        result: ActionResult = await self._actions.dispatch(row, action)
        self._handle_result(action, row, result)

    def _confirm_delete(self, row: ControlPlaneRow) -> None:
        """Delete is destructive — confirm before dispatching, same multi-step
        push_screen(...) -> callback -> run_worker(...) shape as the ``n`` flow."""
        worktree = row.meta.get("worktree") or row.name
        message = f"Delete worktree '{worktree}'?\n\nRemoves the worktree, its branch, and any uncommitted changes."
        self.push_screen(ConfirmModal(message), lambda yes: self._on_delete_confirm(row, yes))

    def _on_delete_confirm(self, row: ControlPlaneRow, yes: bool | None) -> None:
        if not yes:
            return
        self.run_worker(self._do_delete(row))

    async def _do_delete(self, row: ControlPlaneRow) -> None:
        result = await self._actions.dispatch(row, RowAction.DELETE)
        self._handle_result(RowAction.DELETE, row, result)

    async def _review_diff(self, row: ControlPlaneRow) -> None:
        """Suspend the cockpit and hand the terminal to ``git diff`` + pager.

        Diff review can't go through the row-action dispatcher: handlers
        there only see a ``ControlPlaneRuntime`` (no App reference) and pipe
        stdio, but an interactive pager needs the real tty. So this stays a
        view-layer special case — the ref resolution and argv building are
        still pure functions in ``control_plane_actions``.
        """
        worktree = row.meta.get("worktree") or row.name
        try:
            base, branch = await asyncio.to_thread(resolve_diff_refs, str(self._repo_root), worktree)
        except ValueError as err:
            self._show_toast(str(err), variant="warn")
            return
        if not await asyncio.to_thread(has_diff, str(self._repo_root), base, branch):
            self._show_toast(f"No diff: {branch} vs {base}", variant="info")
            return
        args = build_diff_args(str(self._repo_root), base, branch)
        try:
            with self.suspend():
                # timeout=None: interactive pager, same "deliberate no timeout"
                # contract as $EDITOR / tmux attach — the user controls duration.
                subprocess.run(args, check=False, timeout=None)  # noqa: S603 — argv list; git owns the tty + pager
        except Exception as err:  # noqa: BLE001 — SuspendNotSupported under headless test drivers
            self._show_toast(f"diff unavailable: {err}", variant="warn")

    async def _attach_via_suspend(self, worktree: str) -> ActionResult:
        """Suspend the cockpit and hand the terminal to ``owt attach``.

        Wired in as ``ControlPlaneRuntime.backend_attach`` — ``action_attach``
        in control_plane_actions.py already prefers this callable over its own
        piped-subprocess fallback. Attach needs the real tty (tmux/herdr's
        attach step fails outright without one, the same problem diff review
        solves with ``suspend()``), which a runtime handler with no App
        reference can't provide on its own.
        """
        try:
            with self.suspend():
                subprocess.run(  # noqa: S603 — argv list; tmux/herdr owns the tty
                    ["owt", "attach", worktree], cwd=str(self._repo_root), check=False, timeout=None
                )
        except Exception as err:  # noqa: BLE001 — SuspendNotSupported under headless test drivers
            return ActionResult(ok=False, message=f"attach unavailable: {err}")
        return ActionResult(ok=True, message=f"detached from {worktree}")

    def _handle_result(self, action: RowAction, row: ControlPlaneRow, result: ActionResult) -> None:
        if result.handoff:
            self.exit()
            return
        variant = "info" if result.ok else "warn"
        self._show_toast(result.message, variant=variant)
        if result.ok and action in (RowAction.SHIP, RowAction.MERGE, RowAction.ATTACH, RowAction.DELETE):
            self.call_after_refresh(self._tick)

    # ── start work (n) ────────────────────────────────────────────────

    def action_new(self) -> None:
        """Start new work: collect a task, let the user pick the mode, confirm."""
        self.push_screen(InputModal("What do you want to work on?"), self._on_new_task)

    def _on_new_task(self, task: str | None) -> None:
        if not task:
            return
        self._new_task = task
        options = [
            SelectOption(
                value="single",
                label="One worktree + agent",
                description="owt new — a single task",
            ),
            SelectOption(
                value="workflow",
                label="Native Claude workflow (plan-first)",
                description="owt new --workflow — plan-then-execute in one worktree",
            ),
        ]
        self.push_screen(SearchableSelectModal("How should I run this?", options), self._on_new_mode)

    def _on_new_mode(self, mode: str | None) -> None:
        if not mode:
            return
        self._new_mode = mode
        args = build_start_args(self._new_task, mode)
        if args is None:
            self._show_toast(f"Cannot start mode '{mode}'", variant="warn")
            return
        preview = "owt " + " ".join(shlex.quote(a) for a in args)
        self.push_screen(
            ConfirmModal(f"Task: {self._new_task}\nRun:  {preview}\n\nStart?"),
            self._on_new_confirm,
        )

    def _on_new_confirm(self, yes: bool | None) -> None:
        if not yes:
            return
        self._show_toast("Starting…", variant="info")
        self.run_worker(self._do_start_work())

    async def _do_start_work(self) -> None:
        result = await start_work(self._new_task, self._new_mode, str(self._repo_root))
        self._show_toast(result.message, variant="info" if result.ok else "warn")
        if result.ok:
            self.call_after_refresh(self._tick)

    def _show_toast(self, message: str, *, variant: str = "info") -> None:
        try:
            toast = self.query_one("#toast", Static)
        except Exception:  # noqa: BLE001
            return
        palette = get_active_palette()
        color = {
            "info": palette.toast_info,
            "warn": palette.toast_warning,
            "error": palette.toast_error,
            "success": palette.toast_success,
        }.get(variant, palette.toast_info)
        toast.update(Text(f" ● {message}", style=color))
        toast.add_class("visible")
        self.set_timer(3.0 if variant == "info" else 5.0, lambda: toast.remove_class("visible"))

    # ── mouse / direct events (optional, very small) ──────────────────

    def on_key(self, event: events.Key) -> None:
        # Default bindings handle this; left as a placeholder for future
        # row-specific keys (e.g. number keys to jump to a row).
        del event
