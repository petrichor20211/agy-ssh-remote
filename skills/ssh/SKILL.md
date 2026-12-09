---
name: ssh
description: >-
  Work on a remote server over SSH as if it were the local project. Use when the
  user says "/ssh", "ssh to", "connect to the server", names a host like
  user@host or a saved server, asks to run, read or edit something on a server,
  to forward a port from a server, or to disconnect. The `remote` tool connects;
  after that the built-in run_command, read_file, write_file and edit_file tools
  run on the server by themselves.
---

# SSH remote workspace

The plugin routes the built-in tools to the connected server. Your job is to
manage the connection with the `remote` tool and then work normally.

## Connect

```text
remote(action="connect", target="root@gpu-box -p 2202")
remote(action="connect", target="root@gpu-box -p 2202 -i ~/.ssh/id_ed25519 -J bastion.example.com")
remote(action="connect")                      # the last server used
remote(action="connect", target="root@gpu-box:2202")   # a saved server by its key
```

Key login is required (`ssh-copy-id -p PORT user@host`); the tool does not
type passwords. The result names the remote cwd and repeats the user's saved
memories: read them, they are instructions from the user.

## While connected

- `run_command`, `read_file`, `write_file` and `edit_file` execute on the
  server. Pass remote paths, absolute or relative to the remote cwd; a path
  under the local workspace is mapped onto the remote cwd.
- The tool result carries a notice that a hook rewrote `CommandLine` or
  `Path`. That notice is the routing at work; the result is from the server.
- Do not wrap commands in `ssh` yourself and do not use `scp`. `cd` in
  `run_command` persists for the following commands.
- Foreground commands keep their usual timeout. Start long jobs with
  `nohup`/`setsid`, redirect output to a log file, and read the log later.
- `remote(action="status")` shows server, cwd, routing and memories.
- `remote(action="cd", path="/srv/app")` changes and saves the remote cwd.
- `remote(action="exec", command="nvidia-smi")` runs one command and returns
  its tail; use it when you need the output without the tool wrapping.

## Memory and notes

- `remote(action="memory")` reads, `remote(action="memory", text="...")`
  appends, `text="--clear"` clears. The default mode keeps one memory shared
  by all servers; `remote(action="memory", mode="server")` switches to one
  memory per server, the global memory still applying everywhere
  (`global=true` targets it).
- `remote(action="note", text="H100 training box")` labels the server.

## Ports

- `remote(action="forward", specs=["7860:127.0.0.1:7860"])` forwards ports to
  localhost and returns the tools to the local machine (tunnel mode).
- `remote(action="on")` routes the tools to the server again;
  `remote(action="unforward")` stops the forwards.

## Leave

- `remote(action="off")` disconnects; the tools run locally again.
- `remote(action="reload")` reconnects to the same server and cwd.
