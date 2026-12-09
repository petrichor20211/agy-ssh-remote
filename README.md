# agy-ssh-remote

**Let Antigravity work on a remote server as if it were a local project.**

[中文文档](README.zh-CN.md)

`ssh-remote` is an Antigravity (`agy`) plugin, the Antigravity port of [claude-ssh-remote](https://github.com/petrichor20211/claude-ssh-remote) and [pi-ssh-remote](https://github.com/petrichor20211/pi-ssh-remote). After you connect, the agent's own `run_command`, `read_file`, `write_file` and `edit_file` tools run on the server. The agent never has to build `ssh user@host "cd ... && ..."` command lines or copy code to your machine first.

```text
Connect to root@gpu-box -p 2202 and go to /srv/training.
Find out why the last training run failed, fix it, and restart it in the background.
```

## Install

```sh
git clone https://github.com/petrichor20211/agy-ssh-remote
cd agy-ssh-remote && ./install.sh
```

`install.sh` links the checkout into `~/.gemini/config/plugins/ssh-remote` and writes `mcp_config.json` with the absolute path of the server script (`--copy` copies instead of linking, `--uninstall` removes it). The plugin loads in the next `agy` session; `agy plugin validate ~/.gemini/config/plugins/ssh-remote` checks it.

Requirements:

- Locally: `python3` (3.8 or later) and OpenSSH. Key login (`ssh-copy-id -p PORT user@host`) is required; the plugin does not type passwords.
- On the server: `bash`, `cat`, `stat`, `mkdir`, `dirname`.

## Usage

The agent manages the connection with the `remote` tool (served as `remote` on the MCP server `ssh-remote_ssh-remote`). Plain language works: "connect to root@10.0.0.21 -p 30470 and go to /srv/app". The `/ssh` skill describes the actions to the agent.

| Action | What it does |
|---|---|
| `connect` `target="[user@]host [-p PORT] [-i KEY] [-J JUMP]"` | Connect, save the server, and route the tools to it (`-J` goes through a jump host, like `ssh -J`) |
| `connect` (no target) · `connect` `target="user@host:port"` | Reconnect to the last server · to a saved server |
| `status` · `config` | Show the current connection · list saved servers |
| `cd` `path=PATH` | Change the remote working directory (saved as that server's default) |
| `exec` `command=COMMAND` | Run one command remotely and return its output |
| `note` `text=TEXT` · `text="--clear"` | Set or clear the server's label |
| `memory` · `memory` `text=TEXT` · `text="--clear"` | Read, append to, or clear the memory (the shared one in the global mode, the server's in the server mode) |
| `memory` `global=true` ... | The same for the global memory that applies on every server |
| `memory` `mode="global"\|"server"` | Set the memory mode: `global` (default) shares one memory by all servers, `server` keeps one per server |
| `forward` `specs=["LPORT:HOST:RPORT", ...]` | Start port forwards (or the saved ones); tools go back to local |
| `unforward` | Stop the forwards |
| `on` | Route the tools to the server again after `forward` |
| `reload` · `off` | Reconnect · disconnect and return to local |

## How it works

- **run_command**: a `PreToolUse` hook rewrites `CommandLine` into an `ssh` call that runs the command with `bash -lc` in the remote cwd, so Antigravity's own timeout, backgrounding and output handling keep working. A `cd` inside a command carries over to later commands: the wrapper writes the final directory to a file on the server, which the `PostToolUse` hook reads back.
- **read_file / write_file / edit_file**: the `PreToolUse` hook fetches the remote file into a local mirror under the conversation's artifact directory and points `Path` at it; after a write or edit, the `PostToolUse` hook pushes the mirror back to the server and rewrites the result text to name the remote path. Paths under the local workspace are mapped onto the remote cwd; paths under `~/.gemini` (Antigravity's own data) stay local.
- **Connection**: every call in a conversation shares that conversation's OpenSSH ControlMaster socket (`~/.ssh/agy-r-<hash8>-%C`), so each call is fast and closing one conversation does not drop another's tunnels. If the connection drops, the next call opens a new one.
- **Context**: while you are connected, a `PreInvocation` hook injects a system message once per connection: which server and directory the tools run on, plus the global memory and, in the server memory mode, that server's memory.
- **Approval**: the rewritten calls return `decision: allow`, so the wrapped `ssh` command is not shown for approval. Anything the agent runs locally still goes through your normal permission rules.

## Where state is kept

Saved servers, notes, default directories, forwards and memories live in `~/.config/agy-ssh-remote/config.json`; each conversation's active connection lives in `sessions/<id>.json` next to it (override the directory with `AGY_SSH_REMOTE_DATA`). Server memory is keyed by `user@host`, so different ports on the same host share one memory. Passwords and keys are never stored; only the path given to `-i` is saved.

Each `agy` conversation keeps its own active connection and ControlMaster socket, so concurrent conversations stay independent.

## Security

- On first connect, the server's host key is accepted automatically (`StrictHostKeyChecking=accept-new`). If the key changes later, the connection is refused.
- While you are connected, the agent can run any command on the server without asking. Only connect to servers where that is acceptable.

## Limitations

- Key login only; `~/.ssh/config` aliases are not expanded (ProxyJump works through `-J`).
- Files above 4 MB are not fetched for the file tools; use `run_command`.
- The tool result carries Antigravity's notice that a hook rewrote `CommandLine` or `Path`. The injected context tells the agent what that means.
- With `agy --sandbox` (the way Orca starts Antigravity chats), the rewritten `ssh` runs inside the terminal sandbox. Whether that sandbox allows ssh is untested; `"bypassSandbox": true` in `config.json` adds `BypassSandbox` to the rewritten call, which Antigravity may ask you to approve.

## Development

See [CLAUDE.md](CLAUDE.md). Releases are listed in [CHANGELOG.md](CHANGELOG.md).

MIT License.
