"""
Configuration management for open-orchestrator.

Loads configuration from .worktreerc files in the following priority:
1. Path specified via --config flag
2. .worktreerc in current directory
3. .worktreerc.toml in current directory
4. ~/.config/open-orchestrator/config.toml
5. ~/.worktreerc
"""

import logging
from enum import Enum
from pathlib import Path

import toml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from open_orchestrator.models.backend import BackendConfig

logger = logging.getLogger(__name__)


# Accent color for status bar and borders.
# Canonical value lives in open_orchestrator.core.theme.COLORS["accent"].
# Duplicated here to avoid circular imports (config <- core.* <- config).
ACCENT_COLOR = "#00d7d7"


class DroidAutoLevel(str, Enum):
    """Droid auto mode levels for autonomy control."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ClaudeConfig(BaseModel):
    """Claude-specific configuration."""

    model_config = ConfigDict(extra="forbid")


class OpenCodeConfig(BaseModel):
    """OpenCode-specific configuration."""

    model_config = ConfigDict(extra="forbid")

    config_path: str | None = Field(default=None, description="Path to OpenCode configuration file")


class DroidConfig(BaseModel):
    """Droid-specific configuration."""

    model_config = ConfigDict(extra="forbid")

    default_auto_level: DroidAutoLevel | None = Field(default=None, description="Default auto mode level")
    skip_permissions_unsafe: bool = Field(default=False, description="Skip permissions check")


class WorktreeTemplate(BaseModel):
    """Template configuration for common worktree workflows."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., description="Template name")
    description: str = Field(..., description="Template description")
    base_branch: str | None = Field(default=None, description="Default base branch")
    ai_tool: str | None = Field(default=None, description="AI tool to use (registered name)")
    ai_instructions: str | None = Field(default=None, description="Instructions to send to AI")

    @field_validator("ai_tool")
    @classmethod
    def _validate_ai_tool(cls, v: str | None) -> str | None:
        if v is None:
            return v
        from open_orchestrator.core.tool_registry import get_registry

        if get_registry().get(v) is None:
            raise ValueError(f"Unknown AI tool '{v}'. Registered: {get_registry().list_names()}")
        return v

    plan_mode: bool = Field(default=False, description="Start Claude in plan mode")
    install_deps: bool | None = Field(default=None, description="Override auto_install_deps")
    tmux_layout: str | None = Field(default=None, description="Default tmux layout")
    auto_commands: list[str] = Field(default_factory=list, description="Auto-run commands")
    tags: list[str] = Field(default_factory=list, description="Tags for categorizing templates")


class WorktreeConfig(BaseModel):
    """Configuration for worktree operations."""

    model_config = ConfigDict(extra="forbid")

    base_directory: str = Field(default="../", description="Base directory for creating worktrees")
    naming_pattern: str = Field(default="{project}-{branch}", description="Pattern for worktree directory names")
    auto_cleanup_days: int = Field(default=14, description="Days of inactivity before worktree is considered stale")


class TmuxConfig(BaseModel):
    """Configuration for tmux session management."""

    model_config = ConfigDict(extra="forbid")

    default_layout: str = Field(default="single", description="Default tmux pane layout")
    auto_start_ai: bool = Field(default=True, description="Automatically start AI tool in new sessions")
    ai_tool: str = Field(default="claude", description="AI coding tool to start (registered name)")

    @field_validator("ai_tool")
    @classmethod
    def _validate_ai_tool(cls, v: str) -> str:
        from open_orchestrator.core.tool_registry import get_registry

        if get_registry().get(v) is None:
            raise ValueError(f"Unknown AI tool '{v}'. Registered: {get_registry().list_names()}")
        return v

    session_prefix: str = Field(default="owt", description="Prefix for tmux session names")
    mouse_mode: bool = Field(default=True, description="Enable mouse support")
    prefix_key: str = Field(default="C-a", description="tmux prefix key for owt sessions")


class EnvironmentConfig(BaseModel):
    """Configuration for environment setup."""

    model_config = ConfigDict(extra="forbid")

    auto_install_deps: bool = Field(default=True, description="Automatically install dependencies")
    copy_env_file: bool = Field(default=True, description="Copy .env file from main repo")
    adjust_env_paths: bool = Field(default=True, description="Adjust paths in .env file")
    additional_config_files: list[str] = Field(
        default_factory=lambda: [".env.local", ".env.development"],
        description="Additional config files to copy",
    )


class SyncConfig(BaseModel):
    """Configuration for sync operations."""

    model_config = ConfigDict(extra="forbid")

    default_strategy: str = Field(default="merge", description="Default git pull strategy")
    auto_stash: bool = Field(default=True, description="Automatically stash changes before sync")
    prune_remote: bool = Field(default=True, description="Prune remote tracking branches on fetch")


class ActionConfig(BaseModel):
    """A named, project-scoped shell command (``owt run <name>``).

    Commands are parsed with ``shlex`` — no shell, so pipes/redirects/env
    expansion are inert. Wrap in ``sh -c '...'`` for those.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., description="Action name, used as `owt run <name>`")
    command: str = Field(..., description="Command line (parsed with shlex; no shell)")
    on_create: bool = Field(default=False, description="Run automatically after worktree creation")


class Config(BaseModel):
    """Main configuration model for open-orchestrator."""

    model_config = ConfigDict(extra="forbid")

    worktree: WorktreeConfig = Field(default_factory=WorktreeConfig)
    tmux: TmuxConfig = Field(default_factory=TmuxConfig)
    environment: EnvironmentConfig = Field(default_factory=EnvironmentConfig)
    sync: SyncConfig = Field(default_factory=SyncConfig)
    backend: BackendConfig = Field(default_factory=BackendConfig)
    claude: ClaudeConfig = Field(default_factory=ClaudeConfig)
    opencode: OpenCodeConfig = Field(default_factory=OpenCodeConfig)
    droid: DroidConfig = Field(default_factory=DroidConfig)
    templates: dict[str, WorktreeTemplate] = Field(default_factory=dict, description="Custom worktree templates")
    tools: dict[str, dict[str, object]] = Field(default_factory=dict, description="Custom AI tool declarations")
    tool_token_budget: int = Field(default=8000, ge=100, description="Max tokens for deferred tool schemas")
    theme: str = Field(
        default="auto",
        description="UI theme: auto, dark, light, dark-ansi, light-ansi",
    )
    actions: list[ActionConfig] = Field(default_factory=list, description="Named project-scoped quick actions")

    @model_validator(mode="after")
    def _check_unique_action_names(self) -> "Config":
        seen: set[str] = set()
        for action in self.actions:
            if action.name in seen:
                raise ValueError(f"Duplicate action name '{action.name}' in [[actions]]")
            seen.add(action.name)
        return self

    def get_template(self, name: str) -> WorktreeTemplate | None:
        """Get a template by name, checking custom then built-in."""
        if name in self.templates:
            return self.templates[name]
        return get_builtin_template(name)


def get_builtin_templates() -> dict[str, WorktreeTemplate]:
    """Get built-in worktree templates."""
    return {
        "feature": WorktreeTemplate(
            name="feature",
            description="Full feature development - plan first, implement with tests",
            base_branch="develop",
            ai_tool="claude",
            ai_instructions=(
                "Follow this workflow: 1) Plan the implementation, 2) Write tests first (TDD), "
                "3) Implement feature, 4) Document as you go"
            ),
            plan_mode=True,
            tags=["development", "tdd"],
        ),
        "bugfix": WorktreeTemplate(
            name="bugfix",
            description="Quick bugfix workflow - identify root cause, minimal changes",
            base_branch="main",
            ai_tool="claude",
            ai_instructions=(
                "Focus on: 1) Identifying root cause, 2) Writing tests that reproduce the bug, 3) Minimal code changes to fix"
            ),
            tags=["quick", "maintenance"],
        ),
        "hotfix": WorktreeTemplate(
            name="hotfix",
            description="Emergency production fix - fast, focused, minimal risk",
            base_branch="main",
            ai_tool="claude",
            ai_instructions="HOTFIX MODE: 1) Minimal changes only, 2) Must include test, 3) Focus on production stability",
            tags=["urgent", "production"],
        ),
    }


def get_builtin_template(name: str) -> WorktreeTemplate | None:
    """Get a built-in template by name."""
    return get_builtin_templates().get(name)


class ConfigError(Exception):
    """Raised when configuration is invalid."""


# Config keys that existed in 0.4.0 but were deleted in the 0.5.0 cockpit
# reposition (engine features cut). A user upgrading from 0.4.0 has
# valid-yesterday config; map the dead key to *why* it went and tell them
# it's safe to delete — never imply they misspelled something. Keyed by the
# top-level section/key name; values explain the removal.
_REMOVED_CONFIG_KEYS: dict[str, str] = {
    "switchboard": "the legacy switchboard UI was replaced by the control plane",
    "agno": "the Agno intelligence layer was removed",
    "intelligence": "the Agno intelligence layer was removed",
    "critic_enabled": "the critic safety-review feature was removed",
    "critic": "the critic safety-review feature was removed",
    "recall_enabled": "cross-worktree recall/memory was removed",
    "recall": "cross-worktree recall/memory was removed",
    "memory": "cross-worktree recall/memory was removed",
    "swarm": "swarm mode was removed",
}

# Prefixes for families of removed keys (e.g. dream_enabled, dream_interval).
_REMOVED_CONFIG_PREFIXES: tuple[tuple[str, str], ...] = (("dream", "the dream daemon was removed"),)


def _removed_key_reason(top: str) -> str | None:
    """Return why ``top`` was removed in 0.5.0, or None if it's not a known
    removed key (i.e. a genuine typo)."""
    if top in _REMOVED_CONFIG_KEYS:
        return _REMOVED_CONFIG_KEYS[top]
    for prefix, reason in _REMOVED_CONFIG_PREFIXES:
        if top == prefix or top.startswith(f"{prefix}_"):
            return reason
    return None


def _format_validation_error(error: Exception, config_path: Path) -> str:
    """Format a Pydantic ValidationError into a user-friendly message."""
    from pydantic import ValidationError

    if not isinstance(error, ValidationError):
        return str(error)

    lines = [f"Invalid config in {config_path}:"]
    for err in error.errors():
        loc = " → ".join(str(part) for part in err["loc"])
        msg = err["msg"]
        if err["type"] == "extra_forbidden":
            top = str(err["loc"][0]) if err["loc"] else loc
            reason = _removed_key_reason(top)
            if reason is not None:
                lines.append(f"  '{loc}' was removed in 0.5.0 ({reason}). It's safe to delete this key — {config_path}.")
            else:
                lines.append(f"  Unknown key '{loc}'. Remove it or check spelling.")
        else:
            lines.append(f"  [{loc}] {msg}")
    return "\n".join(lines)


def load_config(config_path: str | None = None) -> Config:
    """Load configuration from file or use defaults.

    Raises ConfigError on validation failures (unknown keys, wrong types).
    Falls back to defaults only when no config file is found.
    """
    from pydantic import ValidationError

    search_paths = [
        Path(config_path) if config_path else None,
        Path.cwd() / ".worktreerc",
        Path.cwd() / ".worktreerc.toml",
        Path.home() / ".config" / "open-orchestrator" / "config.toml",
        Path.home() / ".worktreerc",
    ]

    for path in search_paths:
        if path and path.exists():
            try:
                data = toml.load(path)
                # Register custom tools BEFORE Pydantic validation so that the
                # field validators on WorktreeTemplate.ai_tool / TmuxConfig.ai_tool
                # can see custom names declared in the same file.
                raw_tools = data.get("tools")
                if isinstance(raw_tools, dict) and raw_tools:
                    from open_orchestrator.core.tool_registry import get_registry, register_custom_tools

                    register_custom_tools(get_registry(), raw_tools)
                return Config(**data)
            except ValidationError as e:
                raise ConfigError(_format_validation_error(e, path)) from e
            except toml.TomlDecodeError as e:
                raise ConfigError(f"Malformed TOML in {path}: {e}") from e
            except OSError as e:
                logger.warning("Cannot read config %s: %s", path, e)
                continue

    return Config()


def save_config(config: Config, path: Path) -> None:
    """Save configuration to a TOML file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        toml.dump(config.model_dump(mode="json"), f)


def get_default_config_path() -> Path:
    """Get the default configuration file path."""
    return Path.cwd() / ".worktreerc"
