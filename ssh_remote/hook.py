"""Antigravity lifecycle hook for agy-ssh-remote.

Reads one hook payload from stdin and prints the hook result to stdout.
While a remote session is routing, PreToolUse rewrites run_command into an
ssh call and redirects read_file / write_file / edit_file to a local mirror
of the remote file; PostToolUse pushes the mirror back and fixes the result
text. PreInvocation and SessionStart inject the workspace context once.
"""

import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common as c  # noqa: E402

LOG = os.environ.get("AGY_SSH_REMOTE_LOG")


def log(msg: str) -> None:
    if not LOG:
        return
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except OSError:
        pass


def emit(obj: Optional[Dict[str, Any]]) -> None:
    if obj is not None:
        sys.stdout.write(json.dumps(obj))
    sys.stdout.flush()


def deny(reason: str) -> Dict[str, Any]:
    return {"decision": "deny", "reason": "ssh-remote: " + reason}


def local_roots(payload: Dict[str, Any]) -> list:
    roots = list(payload.get("workspacePaths") or [])
    if payload.get("cwd"):
        roots.append(payload["cwd"])
    return roots


def session_id(payload: Dict[str, Any]) -> Optional[str]:
    cid = payload.get("conversationId")
    if isinstance(cid, str) and cid.strip():
        return cid.strip()
    art = payload.get("artifactDirectoryPath")
    if isinstance(art, str) and art.strip():
        return "art-" + hashlib.sha1(art.strip().encode("utf-8")).hexdigest()[:16]
    return None


def mirror_root(payload: Dict[str, Any]) -> str:
    art = payload.get("artifactDirectoryPath")
    if isinstance(art, str) and art.strip():
        return art.strip()
    sid = session_id(payload)
    if sid:
        return str(c.data_dir() / "mirrors" / c.safe_session_id(sid))
    return str(c.data_dir())


def stays_local(path: str, payload: Dict[str, Any]) -> bool:
    """Paths that belong to the agent itself, never to the project: Antigravity's own
    data (tool schemas, transcripts, artifacts) and this plugin's mirror and state."""
    if not path:
        return False
    home = os.path.expanduser("~")
    norm_path = os.path.normpath(os.path.expanduser(path))
    roots = [
        os.path.join(home, ".gemini"),
        os.path.join(home, ".agents"),
        os.path.join(home, ".orca"),
        os.path.join(home, ".orca-remote"),
        os.path.join(home, ".claude"),
        os.path.join(home, ".pi"),
        payload.get("artifactDirectoryPath") or "",
        payload.get("transcriptPath") or "",
        str(c.data_dir()),
    ]
    for root in roots:
        norm_root = os.path.normpath(os.path.expanduser(root)).rstrip("/") if root else ""
        if norm_root and (norm_path == norm_root or norm_path.startswith(norm_root + "/")):
            return True
    return False


# ----------------------------------------------------------------- PreToolUse


def pre_tool(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    sid = session_id(payload)
    session = c.load_session(sid) if sid else None
    if not session or not session.get("routing"):
        return None
    call = payload.get("toolCall") or {}
    name = call.get("name")
    args = call.get("args") or {}
    call_id = str(call.get("id") or "")
    ep = session["endpoint"]
    cp = session.get("controlPath") or c.session_control_path(sid)
    cfg = c.load_config()

    if name == "run_command":
        command = args.get("CommandLine")
        if not isinstance(command, str):
            return None
        track = c.may_change_dir(command)
        cwd_file = session.get("cwdFile") or c.new_cwd_file()
        script = c.remote_bash_script(session["cwd"], command, cwd_file if track else None)
        line = c.shell_line(c.ssh_argv(ep, script, control_path=cp))
        overwrite: Dict[str, Any] = {"CommandLine": line}
        if cfg.get("bypassSandbox"):
            overwrite["BypassSandbox"] = True
        c.put_pending(call_id, {"tool": name, "command": command, "track": track, "cwdFile": cwd_file}, sid)
        return {"decision": "allow", "overwrite": overwrite}

    if name in ("read_file", "write_file", "edit_file"):
        path = args.get("Path")
        if not isinstance(path, str) or not path or stays_local(path, payload):
            return None
        remote = c.resolve_remote_path(session["cwd"], path, session.get("home"), local_roots(payload))
        mirror = c.mirror_path(mirror_root(payload), session["key"], remote)
        try:
            kind, content = c.remote_file_bytes(ep, remote, control_path=cp)
        except RuntimeError as e:
            return deny("%s: %s" % (session["key"], e))
        if kind == "dir":
            return deny("%s is a directory on %s; list it with run_command." % (remote, session["key"]))
        if kind == "missing" and name != "write_file":
            return deny("File does not exist on %s: %s" % (session["key"], remote))
        mirror.parent.mkdir(parents=True, exist_ok=True)
        if kind == "file":
            mirror.write_bytes(content)
        elif mirror.exists():
            mirror.unlink()
        c.put_pending(call_id, {"tool": name, "remote": remote, "mirror": str(mirror), "existed": kind == "file"}, sid)
        return {"decision": "allow", "overwrite": {"Path": str(mirror)}}

    return None


# ----------------------------------------------------------------- PostToolUse


def post_tool(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    sid = session_id(payload)
    call = payload.get("toolCall") or {}
    call_id = str(call.get("id") or "")
    pending = c.take_pending(call_id, sid) if call_id else None
    if not pending:
        return {}
    session = c.load_session(sid) if sid else None
    if not session:
        return {}
    ep = session["endpoint"]
    cp = session.get("controlPath") or c.session_control_path(sid)
    result = payload.get("result") if isinstance(payload.get("result"), str) else ""
    failed = bool(payload.get("error"))

    if pending.get("tool") == "run_command":
        if not pending.get("track"):
            return {}
        r = c.run_ssh(ep, 'f=%s; [ -f "$f" ] && cat "$f" && rm -f "$f"' % pending["cwdFile"], timeout=15, control_path=cp)
        cwd = r.out.strip() if r.code == 0 else ""
        if not cwd or cwd == session["cwd"]:
            return {}
        session["cwd"] = cwd
        c.save_session(session, sid)
        c.update_config(lambda cfg: cfg["endpoints"].setdefault(session["key"], {}).__setitem__("cwd", cwd))
        return {"overwriteResult": result + "\n[ssh-remote] Remote cwd is now %s." % cwd}

    remote = pending.get("remote", "")
    mirror = pending.get("mirror", "")
    where = " (on %s)" % session["key"]
    if pending.get("tool") == "read_file":
        return {"overwriteResult": result.replace(mirror, remote)} if mirror and mirror in result else {}

    if pending.get("tool") in ("write_file", "edit_file"):
        if failed:
            return {"overwriteResult": result.replace(mirror, remote)} if mirror in result else {}
        try:
            content = Path(mirror).read_bytes()
        except OSError as e:
            return {"overwriteResult": "ssh-remote: the edited file could not be read back locally: %s" % e}
        try:
            c.write_remote_file(ep, remote, content, control_path=cp)
        except RuntimeError as e:
            return {"overwriteResult": "ssh-remote: %s was NOT written on %s: %s" % (remote, session["key"], e)}
        text = result.replace(mirror, remote) if mirror in result else result
        if pending.get("tool") == "write_file":
            text = ("Overwrote" if pending.get("existed") else "Created") + " %s%s." % (remote, where)
        elif where not in text:
            text = text.rstrip() + where
        return {"overwriteResult": text}
    return {}


# ----------------------------------------------------------------- context


def context_step(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    cfg = c.load_config()
    sid = session_id(payload)
    session = c.load_session(sid) if sid else None
    text = c.workspace_context(cfg, session)
    art = payload.get("artifactDirectoryPath")
    if isinstance(art, str) and art.strip():
        stamp_dir = Path(art.strip()) / "scratch"
        stamp = stamp_dir / ".ssh-remote-context"
    else:
        stamp_dir = c.data_dir() / "scratch"
        tag = c.safe_session_id(sid) if sid else "default"
        stamp = stamp_dir / (".ssh-remote-context-" + tag)
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest() if text else ""
    try:
        previous = stamp.read_text(encoding="utf-8").strip()
    except OSError:
        previous = ""
    if digest == previous:
        return {}
    try:
        stamp_dir.mkdir(parents=True, exist_ok=True)
        stamp.write_text(digest, encoding="utf-8")
    except OSError:
        pass
    if not text:
        if previous:
            text = "# ssh-remote\nDisconnected: tools run on the local machine again."
        else:
            return {}
    return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}


def main() -> None:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        emit({})
        return
    event = payload.get("hookEventName") or os.environ.get("AGY_SSH_REMOTE_EVENT", "")
    try:
        if event == "PreToolUse":
            emit(pre_tool(payload))
        elif event == "PostToolUse":
            emit(post_tool(payload))
        elif event in ("PreInvocation", "SessionStart"):
            emit(context_step(payload))
        else:
            emit({})
    except Exception as e:  # a broken hook must never block the agent
        log("hook error in %s: %r" % (event, e))
        if event == "PreToolUse":
            emit(deny("the remote routing hook failed (%s); nothing ran locally." % e))
        else:
            emit({})


if __name__ == "__main__":
    main()
