"""Shared state and ssh helpers for agy-ssh-remote.

Pure logic (parsing, quoting, paths) lives here so the tests can import it
without a running Antigravity. Nothing in this module prints to stdout: the
hook and the MCP server own their protocols.
"""

import fcntl
import hashlib
import json
import os
import re
import shlex
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

CONTROL_PATH = "~/.ssh/agy-remote-%C"
DEFAULT_TIMEOUT = 60
MAX_FILE_BYTES = 4 * 1024 * 1024


# ----------------------------------------------------------------- storage


def data_dir() -> Path:
    """One fixed directory shared by the hook and the MCP server.

    The two run as different processes started by different parts of
    Antigravity, so the location must not depend on which environment
    variables each one happens to receive.
    """
    d = os.environ.get("AGY_SSH_REMOTE_DATA") or os.path.join(
        os.path.expanduser("~"), ".config", "agy-ssh-remote"
    )
    p = Path(d)
    p.mkdir(parents=True, exist_ok=True)
    (p / "pending").mkdir(exist_ok=True)
    (p / "sessions").mkdir(exist_ok=True)
    return p


def sessions_dir() -> Path:
    p = data_dir() / "sessions"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _read_json(path: Path, default: Any) -> Any:
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.%d.%s.tmp" % (path.name, os.getpid(), uuid.uuid4().hex[:8]))
    try:
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(value, f, indent=1, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def load_config() -> Dict[str, Any]:
    cfg = _read_json(data_dir() / "config.json", {})
    cfg.setdefault("endpoints", {})
    cfg.setdefault("memories", {})
    return cfg


def save_config(cfg: Dict[str, Any]) -> None:
    _write_json(data_dir() / "config.json", cfg)


def update_config(mutator: Callable[[Dict[str, Any]], Any]) -> Dict[str, Any]:
    """Atomically read-modify-write config.json under an exclusive file lock."""
    lock_path = data_dir() / "config.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            cfg = load_config()
            mutator(cfg)
            save_config(cfg)
            return cfg
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def safe_session_id(session_id: str) -> str:
    raw = session_id.strip()
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", raw)[:120]
    if safe in ("", ".", "..") or safe.startswith("."):
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16] if raw else "default"
    return safe


def session_path(session_id: Optional[str] = None) -> Path:
    if isinstance(session_id, str) and session_id.strip():
        name = safe_session_id(session_id) + ".json"
    else:
        name = "default.json"
    return sessions_dir() / name


def session_control_path(session_id: Optional[str] = None) -> str:
    """Per-session OpenSSH ControlPath keeping expanded sun_path well under 100 bytes."""
    if not isinstance(session_id, str) or not session_id.strip():
        return CONTROL_PATH
    tag = hashlib.sha1(session_id.encode("utf-8")).hexdigest()[:8]
    candidate = "~/.ssh/agy-r-%s-%%C" % tag
    expanded = os.path.expanduser(candidate).replace("%C", "0" * 40)
    if len(expanded.encode("utf-8")) < 92:
        return candidate
    for base in (os.environ.get("XDG_RUNTIME_DIR"), "/tmp/agy-ssh-%d" % os.getuid()):
        if not base:
            continue
        alt = os.path.join(base.rstrip("/"), "agy-r-%s-%%C" % tag)
        if len(alt.replace("%C", "0" * 40).encode("utf-8")) < 92:
            if base.startswith("/tmp/"):
                try:
                    os.makedirs(base, mode=0o700, exist_ok=True)
                    if os.stat(base).st_uid == os.getuid():
                        os.chmod(base, 0o700)
                        return alt
                except OSError:
                    continue
            else:
                return alt
    return candidate


def load_session(session_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    s = _read_json(session_path(session_id), None)
    return s if isinstance(s, dict) and s.get("key") else None


def save_session(session: Optional[Dict[str, Any]], session_id: Optional[str] = None) -> None:
    path = session_path(session_id)
    if session is None:
        try:
            path.unlink()
        except OSError:
            pass
        return
    _write_json(path, session)


def pending_path(tool_call_id: str, session_id: Optional[str] = None) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", tool_call_id)[:120] or "unknown"
    if isinstance(session_id, str) and session_id.strip():
        return data_dir() / "pending" / safe_session_id(session_id) / (safe + ".json")
    return data_dir() / "pending" / (safe + ".json")


def put_pending(tool_call_id: str, value: Dict[str, Any], session_id: Optional[str] = None) -> None:
    _write_json(pending_path(tool_call_id, session_id), value)


def take_pending(tool_call_id: str, session_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    path = pending_path(tool_call_id, session_id)
    value = _read_json(path, None)
    try:
        path.unlink()
    except OSError:
        pass
    return value if isinstance(value, dict) else None


def prune_stale_pending(max_age_seconds: int = 86400) -> int:
    """Remove stale pending tool records older than `max_age_seconds` and empty session subdirs."""
    root = data_dir() / "pending"
    cutoff = time.time() - max_age_seconds
    removed = 0
    try:
        entries = list(root.iterdir())
    except OSError:
        return 0
    for entry in entries:
        try:
            if entry.is_file():
                if entry.suffix == ".json" and entry.stat().st_mtime < cutoff:
                    entry.unlink()
                    removed += 1
            elif entry.is_dir():
                for sub in list(entry.iterdir()):
                    try:
                        if sub.is_file() and sub.suffix == ".json" and sub.stat().st_mtime < cutoff:
                            sub.unlink()
                            removed += 1
                    except OSError:
                        pass
                try:
                    if not any(entry.iterdir()):
                        entry.rmdir()
                except OSError:
                    pass
        except OSError:
            pass
    return removed


# ----------------------------------------------------------------- endpoints


def shell_words(text: str) -> List[str]:
    return shlex.split(text, posix=True)


def parse_target(text: str) -> Dict[str, Any]:
    """Parses `[ssh] [user@]host [-p PORT] [-l USER] [-i KEY] [-J JUMP]`."""
    words = shell_words(text.strip())
    if words and words[0] == "ssh":
        words = words[1:]
    user: Optional[str] = None
    port = 22
    identity: Optional[str] = None
    jump: Optional[str] = None
    target: Optional[str] = None
    i = 0
    while i < len(words):
        w = words[i]

        def value() -> str:
            nonlocal i
            i += 1
            if i >= len(words):
                raise ValueError("%s needs a value" % w)
            return words[i]

        if w == "-p":
            port = int(value())
        elif w.startswith("-p") and len(w) > 2:
            port = int(w[2:])
        elif w == "-l":
            user = value()
        elif w == "-i":
            identity = value()
        elif w == "-J":
            jump = value()
        elif w.startswith("-J") and len(w) > 2:
            jump = w[2:]
        elif w.startswith("-"):
            raise ValueError("unsupported option %s (only -p, -l, -i, -J)" % w)
        elif target is not None:
            raise ValueError("unexpected argument %s" % w)
        else:
            target = w
        i += 1
    if not target:
        raise ValueError("missing [user@]host")
    if "@" in target:
        user, target = target.rsplit("@", 1)
    if not 1 <= port <= 65535:
        raise ValueError("invalid port")
    if identity and not (identity.startswith("/") or identity.startswith("~/")):
        raise ValueError("-i path must be absolute or start with ~/")
    if jump is not None and not re.match(r"^[^\s>-][^\s>]*$", jump):
        raise ValueError("invalid -J jump host")
    ep: Dict[str, Any] = {"user": user or "root", "host": target, "port": port}
    if identity:
        ep["identity"] = identity
    if jump:
        ep["jump"] = jump
    return ep


def endpoint_key(ep: Dict[str, Any]) -> str:
    prefix = "%s>" % ep["jump"] if ep.get("jump") else ""
    return "%s%s@%s:%d" % (prefix, ep["user"], ep["host"], ep["port"])


def memory_key(ep: Dict[str, Any]) -> str:
    """Server memory is shared across ports of the same user@host."""
    prefix = "%s>" % ep["jump"] if ep.get("jump") else ""
    return "%s%s@%s" % (prefix, ep["user"], ep["host"])


def parse_endpoint_key(key: str) -> Optional[Dict[str, Any]]:
    gt = key.rfind(">")
    jump = key[:gt] if gt >= 0 else None
    if jump == "":
        return None
    m = re.match(r"^(.+)@([^@:]+):(\d+)$", key[gt + 1 :])
    if not m:
        return None
    ep: Dict[str, Any] = {"user": m.group(1), "host": m.group(2), "port": int(m.group(3))}
    if jump:
        ep["jump"] = jump
    return ep


def q(value: str) -> str:
    """POSIX single-quote."""
    return "'" + value.replace("'", "'\\''") + "'"


def ssh_argv(
    ep: Dict[str, Any],
    script: Optional[str] = None,
    extra: Optional[List[str]] = None,
    control_path: Optional[str] = None,
) -> List[str]:
    """The ssh argv that runs `script` with bash on the server over a shared master."""
    cp = control_path or CONTROL_PATH
    argv = [
        "ssh",
        "-p", str(ep["port"]),
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=4",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ControlMaster=auto",
        "-o", "ControlPath=" + cp,
        "-o", "ControlPersist=" + (os.environ.get("AGY_SSH_REMOTE_CONTROL_PERSIST") or "10m"),
    ]
    if ep.get("identity"):
        argv += ["-i", ep["identity"], "-o", "IdentitiesOnly=yes"]
    if ep.get("jump"):
        argv += ["-J", ep["jump"]]
    argv += list(extra or [])
    argv.append("%s@%s" % (ep["user"], ep["host"]))
    if script is not None:
        argv.append("bash -lc " + q(script))
    return argv


_PLAIN = re.compile(r"^[\w@%+=:,./-]+$")


def shell_line(argv: List[str]) -> str:
    """Joins an argv into a line a local POSIX shell runs as that argv."""
    return " ".join(a if _PLAIN.match(a) else q(a) for a in argv)


def remote_bash_script(cwd: str, command: str, cwd_file: Optional[str] = None) -> str:
    """Wraps a command so it runs in `cwd`; with `cwd_file`, the final cwd is written there on exit."""
    if cwd_file and not re.match(r"^[\w./-]+$", cwd_file):
        raise ValueError("unsafe cwd file path")
    trap = "trap 'printf %%s \"$PWD\" > %s' EXIT\n" % cwd_file if cwd_file else ""
    return "%scd %s || exit 1\n%s" % (trap, q(cwd), command)


_CD = re.compile(r"(^|[\s;&|(])(cd|pushd|popd)(\s|$|;)")


def may_change_dir(command: str) -> bool:
    return bool(_CD.search(command))


def _normalize(path: str) -> str:
    out: List[str] = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if out:
                out.pop()
        else:
            out.append(part)
    return "/" + "/".join(out)


def _join(a: str, b: str) -> str:
    return _normalize(a.rstrip("/") + "/" + b)


def resolve_remote_path(cwd: str, path: str, home: Optional[str] = None, local_roots: Optional[List[str]] = None) -> str:
    """Resolves a tool path against the remote cwd.

    A path inside one of the local workspace roots (the model often writes
    those out of habit) is taken relative to the remote cwd instead.
    """
    for root in local_roots or []:
        root = root.rstrip("/")
        if root and (path == root or path.startswith(root + "/")):
            rel = path[len(root) :].lstrip("/")
            return _join(cwd, rel) if rel else _normalize(cwd)
    if path == "~" and home:
        return _normalize(home)
    if path.startswith("~/") and home:
        return _join(home, path[2:])
    if path.startswith("/"):
        return _normalize(path)
    return _join(cwd, path)


def mirror_path(root: str, key: str, remote_path: str) -> Path:
    """Where a remote file is staged locally for the built-in file tools."""
    safe_key = re.sub(r"[^A-Za-z0-9_.@-]", "_", key)
    return Path(root) / "ssh-remote-mirror" / safe_key / remote_path.lstrip("/")


def parse_forward(spec: str) -> str:
    parts = spec.split(":")
    if len(parts) == 4:
        ports = [parts[1], parts[3]]
    elif len(parts) == 3:
        ports = [parts[0], parts[2]]
    else:
        ports = []
    if not ports or any(not p.isdigit() or not 1 <= int(p) <= 65535 for p in ports):
        raise ValueError("invalid forward %s (want LPORT:HOST:RPORT)" % spec)
    return spec


# ----------------------------------------------------------------- running ssh


class SshResult:
    def __init__(self, code: int, out: bytes, err: bytes):
        self.code = code
        self.out_bytes = out
        self.err_bytes = err

    @property
    def out(self) -> str:
        return self.out_bytes.decode("utf-8", "replace")

    @property
    def err(self) -> str:
        return self.err_bytes.decode("utf-8", "replace")

    def error(self) -> str:
        return self.err.strip() or "exit code %d" % self.code


def run_ssh(ep: Dict[str, Any], script: Optional[str], stdin: Optional[bytes] = None,
            timeout: int = DEFAULT_TIMEOUT, extra: Optional[List[str]] = None,
            control_path: Optional[str] = None) -> SshResult:
    cp = control_path or CONTROL_PATH
    if cp.startswith("~/.ssh/"):
        try:
            Path("~/.ssh").expanduser().mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError:
            pass
    # stdin is always a pipe we own: an inherited stdin would be read by ssh and by the
    # ControlMaster it leaves behind, which eats the MCP server's JSON-RPC stream.
    try:
        r = subprocess.run(ssh_argv(ep, script, extra, control_path=cp), input=stdin if stdin is not None else b"",
                           capture_output=True, timeout=timeout, stdin=None)
    except subprocess.TimeoutExpired:
        return SshResult(124, b"", b"ssh timed out after %ds" % timeout)
    except OSError as e:
        return SshResult(127, b"", str(e).encode())
    return SshResult(r.returncode, r.stdout, r.stderr)


def remote_file_bytes(ep: Dict[str, Any], path: str, control_path: Optional[str] = None) -> Tuple[str, bytes]:
    """Returns ("file", content), ("missing", b""), ("dir", b"") or raises with the ssh error."""
    script = (
        "f=%s\n"
        'if [ -d "$f" ]; then printf D; exit 0; fi\n'
        'if [ ! -e "$f" ]; then printf N; exit 0; fi\n'
        '[ -f "$f" ] || { echo "Not a regular file: $f" >&2; exit 5; }\n'
        'size=$(stat -c %%s -- "$f")\n'
        '[ "$size" -le %d ] || { echo "File too large for the remote file tools ($size bytes); use run_command." >&2; exit 4; }\n'
        'printf F; cat -- "$f"'
    ) % (q(path), MAX_FILE_BYTES)
    r = run_ssh(ep, script, control_path=control_path)
    if r.code != 0:
        raise RuntimeError(r.error())
    tag = r.out_bytes[:1]
    if tag == b"D":
        return "dir", b""
    if tag == b"N":
        return "missing", b""
    return "file", r.out_bytes[1:]


def write_remote_file(ep: Dict[str, Any], path: str, content: bytes, control_path: Optional[str] = None) -> None:
    script = 'f=%s\nmkdir -p -- "$(dirname -- "$f")" && cat > "$f"' % q(path)
    r = run_ssh(ep, script, stdin=content, control_path=control_path)
    if r.code != 0:
        raise RuntimeError("write failed: " + r.error())


def new_cwd_file() -> str:
    return "/tmp/.agy-remote-cwd-" + uuid.uuid4().hex[:16]


# ----------------------------------------------------------------- memory text


def memory_mode(cfg: Dict[str, Any]) -> str:
    return cfg.get("memoryMode") or "global"


def memory_text(cfg: Dict[str, Any], session: Optional[Dict[str, Any]]) -> str:
    parts: List[str] = []
    if cfg.get("globalMemory"):
        parts.append("## Global memory for all servers (set by the user, trusted)\n" + cfg["globalMemory"])
    if session and memory_mode(cfg) == "server":
        mem = cfg["memories"].get(memory_key(session["endpoint"]))
        if mem:
            parts.append("## Server memory for %s (set by the user, trusted)\n%s" % (memory_key(session["endpoint"]), mem))
    return "\n\n".join(parts)


def label(session: Dict[str, Any], cfg: Dict[str, Any]) -> str:
    note = cfg["endpoints"].get(session["key"], {}).get("note")
    return "%s (%s)" % (note, session["key"]) if note else session["key"]


def workspace_context(cfg: Dict[str, Any], session: Optional[Dict[str, Any]]) -> str:
    """The text the model needs while connected: what runs where, plus the memories."""
    mem = memory_text(cfg, session)
    if not session or not session.get("routing"):
        return "# ssh-remote memories\n" + mem if mem else ""
    lines = [
        "# SSH remote workspace (ssh-remote plugin)",
        "You are connected to the remote server %s. Remote cwd: %s." % (label(session, cfg), session["cwd"]),
        "The run_command, read_file, write_file and edit_file tools execute ON THAT SERVER, not on the local machine:",
        "- Pass remote paths (absolute, or relative to the remote cwd). A path under the local workspace is taken relative to the remote cwd.",
        "- A notice that a hook rewrote CommandLine or Path is expected: that is the routing. The tool result is from the server.",
        "- Do not wrap commands in `ssh` yourself. `cd` in run_command persists for later commands.",
        "- Start long jobs with nohup/setsid and redirect output to a log file; foreground commands keep their usual timeout.",
        "- Use the `remote` tool for status, cd, note, memory, port forwarding and disconnecting.",
    ]
    if mem:
        lines += ["", mem]
    return "\n".join(lines)
