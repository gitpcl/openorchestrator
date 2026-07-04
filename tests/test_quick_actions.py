"""Tests for core.quick_actions — the [[actions]] executor.

Shared by on_create (best-effort, never raises) and ``owt run``
(interactive, exit code matters) so both callers behave identically.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from open_orchestrator.config import ActionConfig, Config
from open_orchestrator.core._path import BinaryNotFoundError
from open_orchestrator.core.quick_actions import (
    QuickActionError,
    build_action_argv,
    find_action,
    run_action,
    run_startup_actions,
)


class TestFindAction:
    def test_finds_by_name(self) -> None:
        cfg = Config(actions=[ActionConfig(name="dev", command="npm run dev")])
        found = find_action(cfg, "dev")
        assert found is not None
        assert found.command == "npm run dev"

    def test_returns_none_when_missing(self) -> None:
        assert find_action(Config(), "nope") is None


class TestBuildActionArgv:
    def test_shlex_splits_and_resolves_binary(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("open_orchestrator.core.quick_actions.resolve_binary", lambda name: f"/usr/bin/{name}")
        assert build_action_argv("npm run dev") == ["/usr/bin/npm", "run", "dev"]

    def test_unbalanced_quotes_raise(self) -> None:
        with pytest.raises(QuickActionError, match="Invalid command"):
            build_action_argv("echo 'unterminated")

    def test_empty_command_raises(self) -> None:
        with pytest.raises(QuickActionError, match="Empty command"):
            build_action_argv("   ")

    def test_binary_not_found_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _raise(name: str) -> str:
            raise BinaryNotFoundError(name, ())

        monkeypatch.setattr("open_orchestrator.core.quick_actions.resolve_binary", _raise)
        with pytest.raises(QuickActionError):
            build_action_argv("bogus-binary --flag")


class TestRunAction:
    @patch("open_orchestrator.core.quick_actions.resolve_binary")
    @patch("subprocess.run")
    def test_capture_mode_success(self, mock_run: MagicMock, mock_resolve: MagicMock, tmp_path: Path) -> None:
        mock_resolve.side_effect = lambda name: name
        mock_run.return_value = subprocess.CompletedProcess(args=["true"], returncode=0)
        result = run_action("ok", "true", tmp_path, capture=True)
        assert result.returncode == 0

    @patch("open_orchestrator.core.quick_actions.resolve_binary")
    @patch("subprocess.run")
    def test_capture_mode_failure_raises_with_output(self, mock_run: MagicMock, mock_resolve: MagicMock, tmp_path: Path) -> None:
        mock_resolve.side_effect = lambda name: name

        def _fake_run(argv, *, cwd, stdout, stderr, text, timeout):  # noqa: ANN001
            stdout.write("boom\n")
            return subprocess.CompletedProcess(args=argv, returncode=1)

        mock_run.side_effect = _fake_run
        with pytest.raises(QuickActionError, match="exited 1"):
            run_action("bad", "false", tmp_path, capture=True)

    @patch("open_orchestrator.core.quick_actions.resolve_binary")
    @patch("subprocess.run")
    def test_capture_mode_timeout_raises(self, mock_run: MagicMock, mock_resolve: MagicMock, tmp_path: Path) -> None:
        mock_resolve.side_effect = lambda name: name
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="sleep 5", timeout=1)
        with pytest.raises(QuickActionError, match="timed out"):
            run_action("slow", "sleep 5", tmp_path, capture=True, timeout=1)

    @patch("open_orchestrator.core.quick_actions.resolve_binary")
    @patch("subprocess.run")
    def test_no_capture_mode_inherits_stdio_and_preserves_exit_code(
        self, mock_run: MagicMock, mock_resolve: MagicMock, tmp_path: Path
    ) -> None:
        mock_resolve.side_effect = lambda name: name
        mock_run.return_value = subprocess.CompletedProcess(args=["false"], returncode=1)
        result = run_action("bad", "false", tmp_path, capture=False, timeout=None)
        assert result.returncode == 1
        # capture=False must not redirect stdout/stderr — argv only, no I/O kwargs.
        _, kwargs = mock_run.call_args
        assert "stdout" not in kwargs
        assert "stderr" not in kwargs

    @patch("open_orchestrator.core.quick_actions.resolve_binary")
    @patch("subprocess.run")
    def test_no_capture_mode_timeout_raises(self, mock_run: MagicMock, mock_resolve: MagicMock, tmp_path: Path) -> None:
        mock_resolve.side_effect = lambda name: name
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="sleep 5", timeout=1)
        with pytest.raises(QuickActionError, match="timed out"):
            run_action("slow", "sleep 5", tmp_path, capture=False, timeout=1)


class TestRunStartupActions:
    def test_only_on_create_actions_run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        calls: list[str] = []
        monkeypatch.setattr(
            "open_orchestrator.core.quick_actions.run_action",
            lambda name, command, cwd, **kw: calls.append(name),  # noqa: ARG005
        )
        cfg = Config(
            actions=[
                ActionConfig(name="deps", command="npm install", on_create=True),
                ActionConfig(name="dev", command="npm run dev", on_create=False),
            ]
        )
        warnings = run_startup_actions(cfg, str(tmp_path))
        assert calls == ["deps"]
        assert warnings == []

    def test_failure_becomes_warning_not_raise(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        def _raise(name: str, command: str, cwd: Path, **kw: object) -> None:
            raise QuickActionError(f"{name} failed")

        monkeypatch.setattr("open_orchestrator.core.quick_actions.run_action", _raise)
        cfg = Config(actions=[ActionConfig(name="deps", command="npm install", on_create=True)])
        warnings = run_startup_actions(cfg, str(tmp_path))
        assert warnings == ["deps failed"]

    def test_extra_commands_run_too(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        calls: list[str] = []
        monkeypatch.setattr(
            "open_orchestrator.core.quick_actions.run_action",
            lambda name, command, cwd, **kw: calls.append(command),  # noqa: ARG005
        )
        run_startup_actions(Config(), str(tmp_path), extra_commands=["echo hi"])
        assert calls == ["echo hi"]
