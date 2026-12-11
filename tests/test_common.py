"""Unit tests for the pure helpers. Run: python3 -m unittest discover -s tests"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "ssh_remote"))

import common as c  # noqa: E402


class ParseTarget(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(c.parse_target("gpu-box"), {"user": "root", "host": "gpu-box", "port": 22})

    def test_full(self):
        ep = c.parse_target("ssh me@h -p 2202 -i ~/.ssh/k -J bastion")
        self.assertEqual(ep, {"user": "me", "host": "h", "port": 2202, "identity": "~/.ssh/k", "jump": "bastion"})
        self.assertEqual(c.endpoint_key(ep), "bastion>me@h:2202")
        self.assertEqual(c.memory_key(ep), "bastion>me@h")
        self.assertEqual(c.parse_endpoint_key(c.endpoint_key(ep)), {"user": "me", "host": "h", "port": 2202, "jump": "bastion"})

    def test_rejects(self):
        for bad in ("", "h -x", "h -p 99999", "h -i relative/key", "a b"):
            with self.assertRaises(ValueError):
                c.parse_target(bad)


class Paths(unittest.TestCase):
    def test_resolve(self):
        self.assertEqual(c.resolve_remote_path("/srv/app", "x/y.py"), "/srv/app/x/y.py")
        self.assertEqual(c.resolve_remote_path("/srv/app", "/etc/hosts"), "/etc/hosts")
        self.assertEqual(c.resolve_remote_path("/srv/app", "~/a", "/root"), "/root/a")
        self.assertEqual(c.resolve_remote_path("/srv/app", "../b"), "/srv/b")

    def test_local_root_maps_to_remote_cwd(self):
        roots = ["/home/me/proj"]
        self.assertEqual(c.resolve_remote_path("/srv/app", "/home/me/proj/src/m.py", None, roots), "/srv/app/src/m.py")
        self.assertEqual(c.resolve_remote_path("/srv/app", "/home/me/proj", None, roots), "/srv/app")
        self.assertEqual(c.resolve_remote_path("/srv/app", "/home/me/project2/x", None, roots), "/home/me/project2/x")

    def test_mirror(self):
        p = c.mirror_path("/art", "root@h:22", "/srv/app/a.py")
        self.assertEqual(str(p), "/art/ssh-remote-mirror/root@h_22/srv/app/a.py")


class Shell(unittest.TestCase):
    def test_quote_and_line(self):
        self.assertEqual(c.q("a'b"), "'a'\\''b'")
        line = c.shell_line(["ssh", "-p", "22", "u@h", "bash -lc 'x'"])
        self.assertEqual(line, "ssh -p 22 u@h 'bash -lc '\\''x'\\'''")

    def test_remote_script(self):
        s = c.remote_bash_script("/srv", "ls", "/tmp/.cwd")
        self.assertTrue(s.startswith("trap 'printf %s \"$PWD\" > /tmp/.cwd' EXIT\n"))
        self.assertIn("cd '/srv' || exit 1\nls", s)
        with self.assertRaises(ValueError):
            c.remote_bash_script("/srv", "ls", "/tmp/bad path")

    def test_may_change_dir(self):
        self.assertTrue(c.may_change_dir("cd x && make"))
        self.assertTrue(c.may_change_dir("make; cd .."))
        self.assertFalse(c.may_change_dir("echo cdrom"))

    def test_ssh_argv(self):
        argv = c.ssh_argv({"user": "u", "host": "h", "port": 2202, "identity": "/k", "jump": "j"}, "pwd")
        self.assertEqual(argv[:3], ["ssh", "-p", "2202"])
        self.assertIn("-J", argv)
        self.assertIn("ControlPersist=10m", argv)
        self.assertEqual(argv[-2:], ["u@h", "bash -lc 'pwd'"])
        old = os.environ.get("AGY_SSH_REMOTE_CONTROL_PERSIST")
        try:
            os.environ["AGY_SSH_REMOTE_CONTROL_PERSIST"] = "5m"
            argv2 = c.ssh_argv({"user": "u", "host": "h", "port": 22}, "pwd")
            self.assertIn("ControlPersist=5m", argv2)
        finally:
            if old is None:
                os.environ.pop("AGY_SSH_REMOTE_CONTROL_PERSIST", None)
            else:
                os.environ["AGY_SSH_REMOTE_CONTROL_PERSIST"] = old

    def test_forward(self):
        self.assertEqual(c.parse_forward("7860:127.0.0.1:7860"), "7860:127.0.0.1:7860")
        with self.assertRaises(ValueError):
            c.parse_forward("abc")


class Context(unittest.TestCase):
    def test_workspace_context(self):
        cfg = {"endpoints": {"u@h:22": {"note": "box"}}, "memories": {}, "globalMemory": "use uv"}
        s = {"key": "u@h:22", "endpoint": {"user": "u", "host": "h", "port": 22}, "cwd": "/srv", "routing": True}
        text = c.workspace_context(cfg, s)
        self.assertIn("box (u@h:22)", text)
        self.assertIn("use uv", text)
        self.assertEqual(c.workspace_context({"endpoints": {}, "memories": {}}, None), "")



class HookLocalPaths(unittest.TestCase):
    def test_stays_local(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "ssh_remote"))
        import hook
        home = os.path.expanduser("~")
        payload = {"artifactDirectoryPath": "/art/x"}
        self.assertTrue(hook.stays_local(home + "/.gemini/antigravity-cli/mcp/s/remote.json", payload))
        self.assertTrue(hook.stays_local(home + "/.orca/agy-sessions/abc/mcp/ssh-remote_ssh-remote/remote.json", payload))
        self.assertTrue(hook.stays_local(home + "/.agents/skills/lark-doc/SKILL.md", payload))
        self.assertTrue(hook.stays_local(home + "/.orca-remote/x", payload))
        self.assertTrue(hook.stays_local(home + "/.claude/x", payload))
        self.assertTrue(hook.stays_local(home + "/.pi/x", payload))
        self.assertTrue(hook.stays_local("/art/x/scratch/a", payload))
        self.assertFalse(hook.stays_local(home + "/orca/workspaces/sglang-omni/amphionlive/README.md", payload))
        self.assertFalse(hook.stays_local("/srv/app/a.py", payload))


if __name__ == "__main__":
    unittest.main()
