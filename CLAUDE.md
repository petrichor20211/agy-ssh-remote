# Repository Instructions

An Antigravity (`agy`) plugin. It is the Antigravity port of `claude-ssh-remote` (`/mnt/g/personal/claude-ssh-remote`) and `pi-ssh-remote` (`/mnt/g/personal/pi-ssh-remote`). When adding features, check how those do it first.

## Layout

- `plugin.json`, `hooks.json`, `mcp_config.template.json`: the plugin manifest, the lifecycle hooks and the MCP server entry. `install.sh` turns the template into `mcp_config.json` (gitignored) with the absolute path of the server script.
- `ssh_remote/common.py`: state files (`config.json`, `sessions/<id>.json`, `pending/`), endpoint parsing, ssh argv, remote scripts, path mapping, context text. Pure helpers live here so tests can import them.
- `ssh_remote/hook.py`: one entry point for every hook event; dispatches on `hookEventName` and scopes session lookups by `conversationId` (with `artifactDirectoryPath` hash fallback). `PreToolUse` rewrites `run_command` and the file tools, `PostToolUse` pushes edits back and fixes result text, `PreInvocation`/`SessionStart` inject the context once per change.
- `ssh_remote/mcp_server.py`: zero-dependency stdio MCP server with the single `remote` tool, keying each `tools/call` by `params._meta["antigravity.google/conversation_id"]`.
- `skills/ssh/SKILL.md`: what the agent reads when it activates the skill. `rules/AGENTS.md`: the short always-on rule.
- `tests/`: `python3 -m unittest discover -s tests`. Must pass on Python 3.8 (`/usr/bin/python3`), which is what Antigravity may find on `PATH`.

## Facts about Antigravity that this plugin relies on (measured 2026-12-08 and 2026-12-09, agy 1.5.27)

- CLI tool names and args: `run_command{CommandLine, WaitMsBeforeAsync, toolSummary, Cwd?, BypassSandbox?}`, `read_file{Path}`, `write_file{Path, Content, Overwrite?}`, `edit_file{Path, Target, Replacement}`. MCP tools are called through `call_mcp_tool{ServerName, ToolName, Arguments}`; a plugin server `X` in plugin `P` is named `P_X`.
- `PreToolUse` output `{"decision": "allow", "overwrite": {...}}` shallow-merges the overwrite into the args; the modified call executes and is what `PostToolUse` sees. Empty stdout is neutral. `PreToolUse` also fires on `call_mcp_tool`, and `overwrite.Arguments` delivers extra keys without stripping against `TOOL["inputSchema"]`.
- `PostToolUse` input includes `result` (the docs say it does not); `{"overwriteResult": "..."}` replaces it.
- MCP `tools/call` `params._meta` includes `antigravity.google/conversation_id` and `antigravity.google/artifacts_dir`, matching `conversationId` and `artifactDirectoryPath` in hook payloads.
- Hooks run with cwd = the directory holding `hooks.json`; they get `PLUGIN_ROOT`, while an MCP server spawned from `agy` inherits `ANTIGRAVITY_CONVERSATION_ID` from a parent shell if set. State therefore lives under `~/.config/agy-ssh-remote`, keyed per conversation from hook payloads and `tools/call` `params._meta` (never startup env vars).
- `ssh` started from the MCP server must get its own stdin pipe: an inherited stdin is read by the ControlMaster and kills the JSON-RPC stream.
- The agent reads `~/.gemini/antigravity-cli/mcp/<server>/<tool>.json` with `read_file` to learn MCP tool schemas; such paths must never be routed to the server.

## Develop

- Install for development with `./install.sh` (a symlink, so edits are live for new hook processes; the MCP server restarts with the agy session).
- Validate with `agy plugin validate .`. Test end to end with a scratch workspace passed through `--settings '{"trustedWorkspaces":["<dir>"]}'`; a `.agents/hooks.json` in that workspace with a `*` matcher that appends stdin to a file shows the real hook payloads.
- Remote scripts are passed as `bash -lc <quoted>`. Quote every path with `q()` and never interpolate unquoted user input.

## Commit convention

`<type>(<scope>): <description>`, lowercase and imperative. Types: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `build`, `ci`, `perf`, `style`, `revert`.

## Versioning and changelog

- Stay on `0.1.x` for small backward-compatible changes and bump the patch for each release. Use `0.2.0` only for a substantial feature set or a compatibility change.
- Record every user-visible change under `[Unreleased]` in `CHANGELOG.md`, in the same commit. Use the categories `Added`, `Changed` and `Fixed`, writing `None` where a category is empty.
- At release: move the `[Unreleased]` entries into the new version, then bump `version` in `plugin.json` and `serverInfo.version` in `mcp_server.py`. Tag `v<version>`, push the tag, and create a GitHub Release whose notes are the changelog entry.
- Do not push tags or create releases unless the user asks for a release.
