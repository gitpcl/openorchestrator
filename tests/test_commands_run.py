"""Tests for ``owt run`` — on-demand execution of a named quick action."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from open_orchestrator.cli import main


class TestRunCommand:
    def test_unknown_action_lists_available_names(
        self, cli_runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".worktreerc").write_text('[[actions]]\nname = "dev"\ncommand = "npm run dev"\n')
        result = cli_runner.invoke(main, ["run", "bogus"])
        assert result.exit_code != 0
        combined = result.output + (result.stderr or "")
        assert "Unknown action" in combined
        assert "dev" in combined

    def test_no_actions_configured_message(self, cli_runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(main, ["run", "dev"])
        assert result.exit_code != 0
        combined = result.output + (result.stderr or "")
        assert "Unknown action" in combined

    def test_executes_in_cwd_with_inherited_stdio(
        self, cli_runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".worktreerc").write_text('[[actions]]\nname = "dev"\ncommand = "npm run dev"\n')

        with patch("open_orchestrator.commands.run_cmd.run_action") as mock_run_action:
            mock_run_action.return_value = subprocess.CompletedProcess(args=["npm"], returncode=0)
            result = cli_runner.invoke(main, ["run", "dev"])

        assert result.exit_code == 0, result.output
        mock_run_action.assert_called_once_with("dev", "npm run dev", tmp_path, capture=False, timeout=None)

    def test_worktree_arg_resolves_path(self, cli_runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".worktreerc").write_text('[[actions]]\nname = "dev"\ncommand = "npm run dev"\n')
        wt_path = tmp_path / "some-worktree"
        wt_path.mkdir()
        wt_manager = MagicMock()
        wt_manager.get.return_value = MagicMock(path=wt_path)

        with (
            patch("open_orchestrator.commands.run_cmd.get_worktree_manager", return_value=wt_manager),
            patch("open_orchestrator.commands.run_cmd.run_action") as mock_run_action,
        ):
            mock_run_action.return_value = subprocess.CompletedProcess(args=["npm"], returncode=0)
            result = cli_runner.invoke(main, ["run", "dev", "some-worktree"])

        assert result.exit_code == 0, result.output
        mock_run_action.assert_called_once_with("dev", "npm run dev", wt_path, capture=False, timeout=None)

    def test_missing_worktree_raises_click_exception(
        self, cli_runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from open_orchestrator.core.worktree import WorktreeNotFoundError

        monkeypatch.chdir(tmp_path)
        (tmp_path / ".worktreerc").write_text('[[actions]]\nname = "dev"\ncommand = "npm run dev"\n')
        wt_manager = MagicMock()
        wt_manager.get.side_effect = WorktreeNotFoundError("worktree 'missing' not found")

        with patch("open_orchestrator.commands.run_cmd.get_worktree_manager", return_value=wt_manager):
            result = cli_runner.invoke(main, ["run", "dev", "missing"])

        assert result.exit_code != 0
        combined = result.output + (result.stderr or "")
        assert "not found" in combined.lower()

    def test_propagates_nonzero_exit_code(self, cli_runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".worktreerc").write_text('[[actions]]\nname = "dev"\ncommand = "npm run dev"\n')

        with patch("open_orchestrator.commands.run_cmd.run_action") as mock_run_action:
            mock_run_action.return_value = subprocess.CompletedProcess(args=["npm"], returncode=3)
            result = cli_runner.invoke(main, ["run", "dev"])

        assert result.exit_code == 3

    def test_quick_action_error_raises_click_exception(
        self, cli_runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from open_orchestrator.core.quick_actions import QuickActionError

        monkeypatch.chdir(tmp_path)
        (tmp_path / ".worktreerc").write_text('[[actions]]\nname = "dev"\ncommand = "npm run dev"\n')

        with patch("open_orchestrator.commands.run_cmd.run_action", side_effect=QuickActionError("binary not found")):
            result = cli_runner.invoke(main, ["run", "dev"])

        assert result.exit_code != 0
        combined = result.output + (result.stderr or "")
        assert "binary not found" in combined
