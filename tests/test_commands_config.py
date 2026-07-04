"""Tests for owt config validate and owt config show commands."""

from __future__ import annotations

from click.testing import CliRunner

from open_orchestrator.cli import main


class TestConfigValidate:
    def test_validate_no_config_file(self, cli_runner: CliRunner) -> None:
        result = cli_runner.invoke(main, ["config", "validate"])
        assert result.exit_code == 0
        assert "valid" in result.output.lower() or "defaults" in result.output.lower()

    def test_validate_invalid_config(self, cli_runner: CliRunner, tmp_path) -> None:
        cfg = tmp_path / "bad.toml"
        cfg.write_text("[tmux]\nunknown_key = true\n")
        result = cli_runner.invoke(main, ["config", "validate", "--config", str(cfg)])
        assert result.exit_code != 0
        assert "unknown" in result.output.lower() or "invalid" in result.output.lower()

    def test_validate_valid_config(self, cli_runner: CliRunner, tmp_path) -> None:
        cfg = tmp_path / "good.toml"
        cfg.write_text('[tmux]\ndefault_layout = "single"\n')
        result = cli_runner.invoke(main, ["config", "validate", "--config", str(cfg)])
        assert result.exit_code == 0


class TestConfigShow:
    def test_show_defaults(self, cli_runner: CliRunner) -> None:
        result = cli_runner.invoke(main, ["config", "show"])
        assert result.exit_code == 0
        assert "worktree" in result.output.lower()
        assert "tmux" in result.output.lower()

    def test_show_contains_sections(self, cli_runner: CliRunner) -> None:
        result = cli_runner.invoke(main, ["config", "show"])
        assert "[worktree]" in result.output
        assert "[tmux]" in result.output


class TestConfigActions:
    def test_valid_actions_array_validates(self, cli_runner: CliRunner, tmp_path) -> None:
        cfg = tmp_path / ".worktreerc"
        cfg.write_text(
            '[[actions]]\nname = "dev"\ncommand = "npm run dev"\n\n'
            '[[actions]]\nname = "deps"\ncommand = "npm install"\non_create = true\n'
        )
        result = cli_runner.invoke(main, ["config", "validate", "--config", str(cfg)])
        assert result.exit_code == 0, result.output

    def test_duplicate_action_names_rejected(self, cli_runner: CliRunner, tmp_path) -> None:
        cfg = tmp_path / ".worktreerc"
        cfg.write_text('[[actions]]\nname = "dev"\ncommand = "a"\n\n[[actions]]\nname = "dev"\ncommand = "b"\n')
        result = cli_runner.invoke(main, ["config", "validate", "--config", str(cfg)])
        assert result.exit_code != 0
        assert "duplicate" in result.output.lower()

    def test_show_renders_actions_array(self, cli_runner: CliRunner, tmp_path) -> None:
        cfg = tmp_path / ".worktreerc"
        cfg.write_text('[[actions]]\nname = "dev"\ncommand = "npm run dev"\n')
        result = cli_runner.invoke(main, ["config", "show", "--config", str(cfg)])
        assert result.exit_code == 0, result.output
        assert "[[actions]]" in result.output
        assert 'name = "dev"' in result.output
        assert 'command = "npm run dev"' in result.output

    def test_show_skips_empty_actions_array(self, cli_runner: CliRunner) -> None:
        result = cli_runner.invoke(main, ["config", "show"])
        assert result.exit_code == 0, result.output
