# Configuration

How Open Orchestrator is configured. For an overview, see the [README](../README.md). For multiplexer backend details (`[backend]`), see [multiplexer-backends.md](multiplexer-backends.md).

## Config File Discovery

Config files are loaded in priority order:
1. `.worktreerc` in current directory
2. `.worktreerc.toml`
3. `~/.config/open-orchestrator/config.toml`
4. `~/.worktreerc`

## Schema

```toml
[worktree]
base_directory = "../"
auto_cleanup_days = 14

[tmux]
auto_start_ai = true
ai_tool = "claude"        # claude, pi, opencode, droid
mouse_mode = true

[environment]
auto_install_deps = true
copy_env_file = true

[backend]
mode = "tmux"                  # tmux | herdr | auto — picks the multiplexer backend
herdr_session = "default"      # named herdr session (selects which socket)
# herdr_socket = "/custom/path/to/herdr.sock"   # override socket location

[[actions]]
name = "dev"
command = "npm run dev"

[[actions]]
name = "deps"
command = "npm install"
on_create = true
```

## Quick Actions

Named, project-scoped shell commands — run them on demand with `owt run <name> [worktree]`, or automatically after every `owt new` with `on_create = true`.

```toml
[[actions]]
name = "dev"              # owt run dev
command = "npm run dev"

[[actions]]
name = "deps"
command = "npm install"
on_create = true          # runs automatically after worktree creation
```

| Key | Default | Purpose |
|-----|---------|---------|
| `name` | _required_ | Action name, used as `owt run <name>` |
| `command` | _required_ | Command line, parsed with `shlex` — no shell, so pipes/redirects/env expansion are inert. Wrap in `sh -c '...'` for those |
| `on_create` | `false` | Run automatically after worktree creation, alongside dependency install |

`owt run <name>` inherits stdio, so dev servers and watchers stream live output; the action's exit code becomes owt's exit code. Without a worktree argument it runs in the current directory; with one, it runs in that worktree's path. `on_create` actions are best-effort — a failing action logs a warning but never blocks worktree creation, matching dependency install's behavior.

## Environment Variables

| Variable | Set by | Purpose |
|----------|--------|---------|
| `OWT_AUTOMATED` | OWT (in automated panes) | Lets user hooks distinguish automated agents from interactive sessions. Check `[ -n "$OWT_AUTOMATED" ]` in hooks to skip restrictions for agents. |
| `OWT_WORKTREE_NAME` | OWT (in all panes) | Current worktree name. Used by MCP peer servers and hooks for identification. |
| `OWT_DB_PATH` | OWT hook/MCP wiring or user override | Points hooks, MCP peer servers, and in-process status tracking at the same SQLite DB. If `~/.open-orchestrator/status.db` is not writable, owt falls back to repo-local or temp-backed storage. |
| `OWT_BACKGROUND` | OWT (auto-detected) or user override | Terminal background hex color for the control plane. Auto-detected via OSC 11 at launch; set manually if detection fails. |

## AI Tool Support

Open Orchestrator auto-detects installed AI tools and offers a picker when multiple are found:

| Tool | Binary | Notes |
|------|--------|-------|
| Claude Code | `claude` | Default, `--dangerously-skip-permissions`; automated/headless agents use `-p` with cat-piped prompts |
| Pi | `pi` | `npm install -g @earendil-works/pi-coding-agent`; automated/headless agents use `-p` with cat-piped prompts; live status via pane scraping |
| OpenCode | `opencode` | Go-based |
| Droid | `droid` | `--skip-permissions-unsafe` by default |
| ClawCore | `clawcore` | Code-as-action engine; **one-shot** — `clawcore run "<task>" "<worktree>" --json` (task passed as argv, not pasted). `curl -fsSL https://raw.githubusercontent.com/clawco-io/clawcore/main/install.sh \| sh` |
| Copilot | `copilot` | GitHub Copilot CLI; **one-shot** — `copilot -p "<task>" -s --allow-all-tools --no-ask-user` (task passed as argv); `--model` via `COPILOT_MODEL`. `npm install -g @github/copilot` |

Auto-pick priority when multiple are installed: `claude > pi > droid > opencode`
(others, including `clawcore` and `copilot`, follow alphabetically). Pick any explicitly with `--ai-tool`.

```bash
owt new "task" --ai-tool claude --plan-mode
owt new "task" --ai-tool pi
owt new "task" --ai-tool opencode
owt new "task" --ai-tool droid
owt new "fix the failing test" --ai-tool clawcore   # one-shot, task via argv
owt new "fix the failing test" --ai-tool copilot     # one-shot, task via argv
```

### Branch Mode (No Worktree)

For quick tasks where a full clone is overkill, use `--in-place` or the `owt branch` alias:

```bash
# Create a branch in the current checkout (faster, zero extra disk)
owt branch "Fix login bug"
owt new "Add tests" --in-place

# All lifecycle commands auto-detect branch mode
owt merge fix-login-bug
owt ship fix-login-bug

# Control plane shows branch sessions in IN FLIGHT just like worktree sessions
owt
```

### Custom AI Tools

Register any AI coding tool via config — no code changes needed:

```toml
[tools.mytool]
binary = "my-ai-tool"
command_template = "{binary} --interactive"
prompt_flag = "-p"
supports_hooks = false
install_hint = "Install from https://..."
known_paths = ["~/.local/bin/mytool"]
```

| Key | Default | Purpose |
|-----|---------|---------|
| `binary` | tool name | Executable to resolve (via the allowlisted PATH + `known_paths`) |
| `command_template` | `{binary}` | Launch command; `{binary}` is substituted with the resolved path |
| `prompt_flag` | _none_ | Flag appended with the prompt for REPL tools (e.g. `-p`) |
| `supports_hooks` / `supports_headless` / `supports_plan_mode` | `false` | Capability flags |
| `task_via_args` | `false` | See below |
| `known_paths` | `[]` | Extra install locations to probe beyond PATH |

**Task delivery — paste vs. argv.** REPL/TUI agents boot an interactive
session and OWT pastes the task in after startup (the default). One-shot
agents take the task as a command-line argument instead. Set
`task_via_args = true` and use `{{task}}` / `{{worktree}}` placeholders in
`command_template`; OWT shell-quotes and substitutes both, then runs the
command directly and **skips** the prompt paste/stdin entirely:

```toml
# A one-shot, task-via-argv tool (this is how the built-in `clawcore` is wired)
[tools.myengine]
binary = "myengine"
command_template = "{binary} run {{task}} {{worktree}} --json"
task_via_args = true
supports_headless = true
known_paths = ["~/go/bin/myengine"]
```

## Project Detection

Automatically detects project type and installs dependencies:

| Type | Detection | Package Manager |
|------|-----------|----------------|
| Python | `pyproject.toml`, `uv.lock`, `requirements.txt` | uv > poetry > pipenv > pip |
| Node.js | `package.json`, `bun.lockb`, `pnpm-lock.yaml` | bun > pnpm > yarn > npm |
| Rust | `Cargo.toml` | cargo |
| Go | `go.mod` | go |
| PHP | `composer.json` | composer |

## Conflict Guard

Conflict Guard is always on — no configuration needed. owt tracks the files each worktree modifies (in the status DB) and reports overlaps between worktrees so you see brewing collisions before they reach a merge:

- The **READY TO SHIP** lane and `owt queue` show a per-worktree overlap count.
- Active merge conflicts (MERGE_HEAD / rebase-in-progress) surface in the **NEEDS YOU** lane.

The detection lives in `MergeManager.check_file_overlaps()` / `plan_merge_order()` — pure and AI-free.

## MCP Peer Communication (Optional)

Install with `pip install open-orchestrator[mcp]` to enable agent-to-agent communication via MCP. Each agent's Claude Code session gets an MCP server providing peer discovery and messaging tools.

### How It Works

When `owt new` creates a worktree, an `owt-peers` MCP server config is injected into `.claude/settings.local.json`. Claude Code spawns the server process (stdio), which reads/writes to the shared SQLite database. No broker daemon needed — all coordination happens through the existing `status.db` with WAL mode.

```
Agent A (feat/auth)              Agent B (feat/api)
     |                                |
  Claude Code                     Claude Code
     |                                |
  MCP Server (stdio)             MCP Server (stdio)
     |                                |
     +-------> status.db <------------+
```

### Agent Tools

| Tool | Purpose |
|------|---------|
| `list_peers` | Discover active agents (name, branch, status, summary) |
| `send_message` | Send to a peer (`to_peer="*"` broadcasts) |
| `check_messages` | Read unread messages from peers |
| `set_summary` | Update visible status for coordination |
| `get_peer_files` | Check what files a peer is editing |

### Example Agent Conversation

```
Agent A (auth-jwt):
  list_peers() → [{name: "api-refactor", branch: "refactor/api-v2", status: "working"}]
  send_message("api-refactor", "I'm adding auth middleware to server.py — are you touching it?")

Agent B (api-refactor):
  check_messages() → [{from: "auth-jwt", message: "...are you touching it?"}]
  send_message("auth-jwt", "No, only routes.py and models.py. Go ahead.")
```

Gracefully degrades — if MCP SDK is not installed, worktrees are created without the peer server config. Claude Code handles missing MCP servers without errors.
