# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- `remote` MCP tool: connect, status, config, cd, exec, off, reload, on, note, memory (global or per server), forward, unforward.
- Hooks that run `run_command`, `read_file`, `write_file` and `edit_file` on the connected server, with `cd` carried over between commands and a mirror-and-push path for the file tools.
- A system message injected once per connection with the server, remote cwd and the user's memories.
- `ssh` skill and an always-on rule describing the routing to the agent.
- `install.sh` to link or copy the plugin into `~/.gemini/config/plugins`.

### Changed

- None

### Fixed

- Isolate active SSH sessions (`sessions/<conversation>.json`), pending tool state, and OpenSSH ControlMaster sockets (`~/.ssh/agy-r-<hash8>-%C`) per Antigravity conversation, and write JSON files atomically through PID+UUID temp files.
