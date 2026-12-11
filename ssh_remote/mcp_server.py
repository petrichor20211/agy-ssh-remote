"""Stdio MCP server exposing the `remote` tool for agy-ssh-remote.

Zero dependencies: newline-delimited JSON-RPC 2.0 on stdin/stdout, the
subset of MCP that Antigravity needs (initialize, tools/list, tools/call,
ping). State is shared with the hook through the files in common.data_dir().
"""

import hashlib
import json
import os
import sys
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common as c  # noqa: E402

PROTOCOL = "2025-06-18"

USAGE = (
    "remote actions: connect (target like 'root@host -p 2202 [-i KEY] [-J JUMP]', or a saved key/no target for the "
    "last server); status; config (saved servers); cd (path); exec (command); off; reload; on; note (text|--clear); "
    "memory (text appends, no text reads, '--clear' clears; global: true for the shared memory; mode global|server); "
    "forward (specs LPORT:HOST:RPORT); unforward."
)

TOOL = {
    "name": "remote",
    "description": (
        "Manage the SSH remote workspace. While connected, run_command, read_file, write_file and edit_file already run "
        "on the remote server, so do not wrap commands in ssh yourself. " + USAGE
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["connect", "status", "config", "cd", "exec", "off", "reload", "on", "note", "memory", "forward", "unforward"],
            },
            "target": {"type": "string", "description": "connect: [user@]host [-p PORT] [-i KEY] [-J JUMP], or a saved user@host:port"},
            "path": {"type": "string", "description": "cd: remote directory"},
            "command": {"type": "string", "description": "exec: one shell command to run on the server"},
            "text": {"type": "string", "description": "note / memory text"},
            "global": {"type": "boolean", "description": "memory: use the memory shared by all servers"},
            "mode": {"type": "string", "enum": ["global", "server"], "description": "memory: set the memory mode"},
            "specs": {"type": "array", "items": {"type": "string"}, "description": "forward: LPORT:HOST:RPORT"},
        },
        "required": ["action"],
    },
}


class ToolError(Exception):
    pass


# ----------------------------------------------------------------- actions


def resolve_session_id(args: Dict[str, Any], meta: Optional[Dict[str, Any]] = None) -> str:
    if isinstance(meta, dict):
        cid = meta.get("antigravity.google/conversation_id")
        if isinstance(cid, str) and cid.strip():
            return cid.strip()
    if isinstance(args, dict):
        raw = args.get("_session")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    if isinstance(meta, dict):
        art = meta.get("antigravity.google/artifacts_dir")
        if isinstance(art, str) and art.strip():
            return "art-" + hashlib.sha1(art.strip().encode("utf-8")).hexdigest()[:16]
    env_sid = os.environ.get("AGY_SSH_REMOTE_SESSION")
    if env_sid and env_sid.strip():
        return env_sid.strip()
    return "pid-%d" % os.getppid()


def _control_path(s: Dict[str, Any], session_id: Optional[str]) -> str:
    return s.get("controlPath") or c.session_control_path(session_id)


def require_session(session_id: Optional[str] = None) -> Dict[str, Any]:
    s = c.load_session(session_id)
    if not s:
        raise ToolError("Not connected. Use action connect with a target like 'root@host -p 22' first.")
    return s


def connect(target: Optional[str], cwd: Optional[str] = None, session_id: Optional[str] = None) -> str:
    sid = session_id or resolve_session_id({})
    cfg = c.load_config()
    if target and target.strip():
        ep = c.parse_endpoint_key(target.strip()) or c.parse_target(target)
    else:
        key = cfg.get("active")
        ep = c.parse_endpoint_key(key) if key else None
        if not ep:
            raise ToolError("No saved server. " + USAGE)
    key = c.endpoint_key(ep)
    saved = cfg["endpoints"].get(key, {})
    if not ep.get("identity") and saved.get("identity"):
        ep["identity"] = saved["identity"]
    target_dir = cwd or saved.get("cwd")
    if not target_dir or target_dir == "~":
        goto = "cd"
    elif target_dir.startswith("~/"):
        goto = 'cd "$HOME"/' + c.q(target_dir[2:])
    else:
        goto = "cd " + c.q(target_dir)
    cp = c.session_control_path(sid)
    r = c.run_ssh(ep, goto + " || exit 2\nprintf '%s\\n%s\\n' \"$HOME\" \"$PWD\"", timeout=30, control_path=cp)
    if r.code != 0:
        hint = ""
        if "Permission denied" in r.err:
            hint = " Key login is required (ssh-copy-id, or connect with -i KEY)."
        raise ToolError("cannot connect to %s: %s%s" % (key, r.error(), hint))
    lines = r.out.strip().split("\n")
    home, pwd = (lines + ["", ""])[:2]
    session = {
        "key": key,
        "endpoint": ep,
        "cwd": pwd,
        "home": home,
        "routing": True,
        "forwards": [],
        "cwdFile": c.new_cwd_file(),
        "controlPath": cp,
    }
    def _update(locked_cfg: Dict[str, Any]) -> None:
        saved_now = locked_cfg["endpoints"].get(key, {})
        locked_cfg["endpoints"][key] = dict(saved_now, identity=ep.get("identity"), cwd=pwd)
        locked_cfg["active"] = key

    cfg = c.update_config(_update)
    c.save_session(session, sid)
    try:
        c.prune_stale_pending()
    except OSError:
        pass
    text = "Connected to %s. Remote cwd: %s. run_command, read_file, write_file and edit_file now run on this server." % (
        c.label(session, cfg), pwd)
    mem = c.memory_text(cfg, session)
    return text + ("\n\n" + mem if mem else "")


def disconnect(session_id: Optional[str] = None) -> str:
    s = c.load_session(session_id)
    if not s:
        return "Not connected."
    c.run_ssh(s["endpoint"], None, extra=["-O", "exit"], timeout=10, control_path=_control_path(s, session_id))
    c.save_session(None, session_id)
    try:
        c.prune_stale_pending()
    except OSError:
        pass
    return "Disconnected from %s. Tools run locally again." % s["key"]


def change_dir(path: Optional[str], session_id: Optional[str] = None) -> str:
    s = require_session(session_id)
    target = c.resolve_remote_path(s["cwd"], path or "~", s.get("home"))
    r = c.run_ssh(s["endpoint"], "cd %s && pwd" % c.q(target), control_path=_control_path(s, session_id))
    if r.code != 0:
        raise ToolError(r.error())
    cwd = r.out.strip()
    s["cwd"] = cwd
    c.save_session(s, session_id)
    c.update_config(lambda cfg: cfg["endpoints"].setdefault(s["key"], {}).__setitem__("cwd", cwd))
    return "Remote cwd: " + cwd


def status(session_id: Optional[str] = None) -> str:
    s = c.load_session(session_id)
    cfg = c.load_config()
    if not s:
        return "Not connected; tools run locally." + ("\nGlobal memory:\n" + cfg["globalMemory"] if cfg.get("globalMemory") else "")
    shared = c.memory_mode(cfg) == "global"
    lines = [
        "Server: " + c.label(s, cfg),
        "Remote cwd: " + s["cwd"],
        "Routing: " + ("run_command/read_file/write_file/edit_file run remotely" if s.get("routing") else "tunnel only (tools local)"),
        "Forwards: " + (", ".join(s.get("forwards") or []) or "none"),
        "Memory mode: " + ("global (one memory shared by all servers)" if shared else "server"),
    ]
    if not shared:
        mem = cfg["memories"].get(c.memory_key(s["endpoint"]))
        lines.append("Memory: " + ("\n" + mem if mem else "none"))
    lines.append("Global memory: " + ("\n" + cfg["globalMemory"] if cfg.get("globalMemory") else "none"))
    return "\n".join(lines)


def show_config() -> str:
    cfg = c.load_config()
    keys = list(cfg["endpoints"])
    if not keys:
        return "No saved servers."
    out: List[str] = []
    for k in keys:
        e = cfg["endpoints"][k]
        ep = c.parse_endpoint_key(k)
        mem = cfg["memories"].get(c.memory_key(ep)) if ep else None
        out.append("%s %s%s" % ("*" if k == cfg.get("active") else " ", k, "  - " + e["note"] if e.get("note") else ""))
        if e.get("cwd"):
            out.append("    cwd: " + e["cwd"])
        if e.get("identity"):
            out.append("    key: " + e["identity"])
        if e.get("forwards"):
            out.append("    forwards: " + " ".join(e["forwards"]))
        if mem:
            out.append("    memory: " + mem.replace("\n", " ")[:100])
    return "\n".join(out)


def set_note(text: str, session_id: Optional[str] = None) -> str:
    s = require_session(session_id)
    note = None if text.strip() == "--clear" else (text.strip() or None)

    def _update(locked_cfg: Dict[str, Any]) -> None:
        entry = locked_cfg["endpoints"].setdefault(s["key"], {})
        if note:
            entry["note"] = note
        else:
            entry.pop("note", None)

    c.update_config(_update)
    return "Note for %s: %s" % (s["key"], note) if note else "Note cleared for %s." % s["key"]


def memory(text: Optional[str], use_global: bool, session_id: Optional[str] = None) -> str:
    cfg = c.load_config()
    ep = None if (use_global or c.memory_mode(cfg) == "global") else require_session(session_id)["endpoint"]
    key = None if ep is None else c.memory_key(ep)
    name = "memory for %s" % key if key else "global memory"

    if text is None or not text.strip():
        current = cfg["memories"].get(key) if key else cfg.get("globalMemory")
        return "%s:\n%s" % (name.capitalize(), current) if current else "No %s." % name

    result_holder: Dict[str, str] = {}

    def _update(locked_cfg: Dict[str, Any]) -> None:
        current = locked_cfg["memories"].get(key) if key else locked_cfg.get("globalMemory")

        def put(value: Optional[str]) -> None:
            if key is None:
                if value:
                    locked_cfg["globalMemory"] = value
                else:
                    locked_cfg.pop("globalMemory", None)
            elif value:
                locked_cfg["memories"][key] = value
            else:
                locked_cfg["memories"].pop(key, None)

        if text.strip() == "--clear":
            put(None)
            result_holder["msg"] = "%s cleared." % name.capitalize()
            return
        add = text.strip()
        if current and current.endswith(add):
            result_holder["msg"] = "%s already ends with that." % name.capitalize()
            return
        value = (current + "\n" + add) if current else add
        put(value)
        result_holder["msg"] = "%s:\n%s" % (name.capitalize(), value)

    c.update_config(_update)
    return result_holder["msg"]


def set_memory_mode(mode: str) -> str:
    if mode not in ("global", "server"):
        raise ToolError("memory mode must be global or server")
    cfg = c.update_config(lambda locked_cfg: locked_cfg.__setitem__("memoryMode", mode))
    unused = list(cfg["memories"])
    note = " Server memories kept but not used in this mode: %s." % ", ".join(unused) if unused and mode == "global" else ""
    return ("Memory mode: global. Every server reads and writes the global memory." + note) if mode == "global" else (
        "Memory mode: server. Each server keeps its own memory; the global memory still applies on every server.")


def forward(specs: List[str], session_id: Optional[str] = None) -> str:
    s = require_session(session_id)
    cfg = c.load_config()
    saved = cfg["endpoints"].get(s["key"], {})
    wanted = [c.parse_forward(x) for x in (specs or saved.get("forwards") or [])]
    if not wanted:
        raise ToolError("No forwards given or saved. Example: forward 7860:127.0.0.1:7860")
    cp = _control_path(s, session_id)
    started: List[str] = []
    for spec in wanted:
        if spec in s.get("forwards", []):
            continue
        r = c.run_ssh(s["endpoint"], None, extra=["-O", "forward", "-L", spec], timeout=15, control_path=cp)
        if r.code != 0:
            raise ToolError("forward %s failed: %s" % (spec, r.error()))
        started.append(spec)
    if specs:
        def _update_forwards(locked_cfg: Dict[str, Any]) -> None:
            entry = locked_cfg["endpoints"].setdefault(s["key"], {})
            entry["forwards"] = sorted(set((entry.get("forwards") or []) + wanted))

        c.update_config(_update_forwards)
    s["forwards"] = (s.get("forwards") or []) + started
    s["routing"] = False
    c.save_session(s, session_id)
    return "Forwarding %s (localhost -> %s). Tools now run locally; action 'on' routes them back." % (", ".join(s["forwards"]), s["key"])


def unforward(session_id: Optional[str] = None) -> str:
    s = require_session(session_id)
    cp = _control_path(s, session_id)
    for spec in s.get("forwards") or []:
        c.run_ssh(s["endpoint"], None, extra=["-O", "cancel", "-L", spec], timeout=15, control_path=cp)
    s["forwards"] = []
    c.save_session(s, session_id)
    return "Port forwards stopped."


def route_on(session_id: Optional[str] = None) -> str:
    s = require_session(session_id)
    s["routing"] = True
    c.save_session(s, session_id)
    return "Tools route to %s again (cwd %s)." % (s["key"], s["cwd"])


def exec_command(command: str, session_id: Optional[str] = None) -> str:
    s = require_session(session_id)
    if not command.strip():
        raise ToolError("exec needs a command")
    r = c.run_ssh(
        s["endpoint"],
        c.remote_bash_script(s["cwd"], command),
        timeout=120,
        control_path=_control_path(s, session_id),
    )
    out = (r.out + ("\n[stderr]\n" + r.err if r.err else "")).rstrip()
    tail = "\n".join(out.split("\n")[-200:])
    return "$ %s\n%s%s" % (command, tail, "\n[exit %d]" % r.code if r.code else "")


def reload(session_id: Optional[str] = None) -> str:
    s = require_session(session_id)
    disconnect(session_id)
    return connect(s["key"], s["cwd"], session_id=session_id)


def run_action(args: Dict[str, Any], session_id: Optional[str] = None) -> str:
    sid = session_id or resolve_session_id(args)
    action = args.get("action")
    if action == "connect":
        return connect(args.get("target"), session_id=sid)
    if action == "status":
        return status(sid)
    if action == "config":
        return show_config()
    if action == "cd":
        return change_dir(args.get("path"), sid)
    if action == "exec":
        return exec_command(args.get("command") or "", sid)
    if action == "off":
        return disconnect(sid)
    if action == "reload":
        return reload(sid)
    if action == "on":
        return route_on(sid)
    if action == "note":
        return set_note(args.get("text") or "", sid)
    if action == "memory":
        if args.get("mode"):
            return set_memory_mode(args["mode"])
        return memory(args.get("text"), bool(args.get("global")), sid)
    if action == "forward":
        return forward(list(args.get("specs") or []), sid)
    if action == "unforward":
        return unforward(sid)
    raise ToolError("Unknown action %r. %s" % (action, USAGE))


# ----------------------------------------------------------------- JSON-RPC


def reply(msg_id: Any, result: Any) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}) + "\n")
    sys.stdout.flush()


def reply_error(msg_id: Any, code: int, message: str) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}) + "\n")
    sys.stdout.flush()


def handle(msg: Dict[str, Any]) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        version = params.get("protocolVersion") or PROTOCOL
        reply(msg_id, {
            "protocolVersion": version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "agy-ssh-remote", "version": "0.1.0"},
            "instructions": "Call remote(action='connect', target='user@host -p PORT') to work on a server; the built-in "
                            "shell and file tools then run there.",
        })
    elif method == "ping":
        reply(msg_id, {})
    elif method == "tools/list":
        reply(msg_id, {"tools": [TOOL]})
    elif method == "tools/call":
        if params.get("name") != "remote":
            reply_error(msg_id, -32602, "unknown tool %r" % params.get("name"))
            return
        try:
            raw_args = params.get("arguments")
            args = raw_args if isinstance(raw_args, dict) else {}
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
            sid = resolve_session_id(args, meta)
            text = run_action(args, session_id=sid)
            reply(msg_id, {"content": [{"type": "text", "text": text}], "isError": False})
        except (ToolError, ValueError) as e:
            reply(msg_id, {"content": [{"type": "text", "text": "ssh-remote: %s" % e}], "isError": True})
        except Exception as e:  # keep the server alive whatever happens
            reply(msg_id, {"content": [{"type": "text", "text": "ssh-remote: internal error: %r" % e}], "isError": True})
    elif method and method.startswith("notifications/"):
        return
    elif msg_id is not None:
        reply_error(msg_id, -32601, "method not found: %s" % method)


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, list):
            for m in msg:
                handle(m)
        elif isinstance(msg, dict):
            handle(msg)


if __name__ == "__main__":
    main()
