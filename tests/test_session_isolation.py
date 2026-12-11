"""Unit tests for per-conversation session isolation. Run: python3 -m unittest discover -s tests"""

import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "ssh_remote"))

import common as c  # noqa: E402
import hook  # noqa: E402
import mcp_server  # noqa: E402


class _TempDataTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self._env_patch = mock.patch.dict(os.environ, {"AGY_SSH_REMOTE_DATA": str(self.data_dir)})
        self._env_patch.start()

    def tearDown(self):
        self._env_patch.stop()
        self._tmp.cleanup()


class SessionStorageTests(_TempDataTestCase):
    def test_load_save_session_isolation_and_ignores_legacy(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        legacy = {
            "key": "legacy@old-host:22",
            "endpoint": {"user": "legacy", "host": "old-host", "port": 22},
            "cwd": "/old",
            "routing": True,
        }
        (self.data_dir / "session.json").write_text(json.dumps(legacy), encoding="utf-8")

        self.assertIsNone(c.load_session())
        self.assertIsNone(c.load_session("conv-a"))
        self.assertIsNone(c.load_session("conv-b"))

        sess_a = {
            "key": "u1@host-a:22",
            "endpoint": {"user": "u1", "host": "host-a", "port": 22},
            "cwd": "/srv/a",
            "routing": True,
        }
        sess_b = {
            "key": "u2@host-b:2202",
            "endpoint": {"user": "u2", "host": "host-b", "port": 2202},
            "cwd": "/srv/b",
            "routing": False,
        }
        c.save_session(sess_a, "conv-a")
        c.save_session(sess_b, "conv-b")

        self.assertNotEqual(c.session_path("conv-a"), c.session_path("conv-b"))
        self.assertEqual(c.session_path("conv-a").parent, c.sessions_dir())
        self.assertEqual(c.load_session("conv-a")["cwd"], "/srv/a")
        self.assertEqual(c.load_session("conv-b")["cwd"], "/srv/b")

        c.save_session(None, "conv-a")
        self.assertIsNone(c.load_session("conv-a"))
        self.assertEqual(c.load_session("conv-b")["key"], "u2@host-b:2202")

    def test_safe_session_id_prevents_traversal(self):
        for bad in ("../../etc/passwd", "..", ".", ".hidden", "a/b:c"):
            p = c.session_path(bad)
            self.assertEqual(p.parent, c.sessions_dir())
            self.assertFalse(p.name.startswith("."))

    def test_session_control_path_isolated_and_short(self):
        cp_a = c.session_control_path("conv-a")
        cp_b = c.session_control_path("conv-b")
        self.assertNotEqual(cp_a, cp_b)
        self.assertNotEqual(cp_a, c.CONTROL_PATH)
        self.assertNotEqual(cp_b, c.CONTROL_PATH)
        self.assertEqual(c.session_control_path(None), c.CONTROL_PATH)

        for cp in (cp_a, cp_b):
            expanded = os.path.expanduser(cp).replace("%C", "0" * 40)
            self.assertLess(len(expanded.encode("utf-8")), 100)

        long_home = Path(self._tmp.name) / ("h" * 80)
        runtime_dir = Path(self._tmp.name) / "rt"
        runtime_dir.mkdir(parents=True, exist_ok=True)
        with mock.patch.dict(os.environ, {"HOME": str(long_home), "XDG_RUNTIME_DIR": str(runtime_dir)}):
            cp_long = c.session_control_path("conv-long")
            expanded_long = os.path.expanduser(cp_long).replace("%C", "0" * 40)
            self.assertLess(len(expanded_long.encode("utf-8")), 100)

    def test_write_json_concurrent_atomic(self):
        target = self.data_dir / "concurrent.json"
        errors = []

        def worker(tid):
            try:
                for i in range(15):
                    c._write_json(target, {"tid": tid, "i": i})
                    data = c._read_json(target, None)
                    self.assertIsInstance(data, dict)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        leftovers = [p.name for p in self.data_dir.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_update_config_concurrent_preserves_all_keys(self):
        errors = []

        def worker(tid):
            try:
                for i in range(10):
                    key = "u%d@h%d:22" % (tid, i)
                    c.update_config(lambda cfg, k=key: cfg["endpoints"].__setitem__(k, {"cwd": "/srv/" + k}))
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        cfg = c.load_config()
        self.assertEqual(len(cfg["endpoints"]), 40)

    def test_prune_stale_pending(self):
        pending_root = c.data_dir() / "pending"
        pending_root.mkdir(parents=True, exist_ok=True)
        legacy_old = pending_root / "call_old.json"
        legacy_old.write_text("{}", encoding="utf-8")
        old_dir = pending_root / "conv-old"
        old_dir.mkdir()
        sub_old = old_dir / "call_1.json"
        sub_old.write_text("{}", encoding="utf-8")
        fresh_dir = pending_root / "conv-fresh"
        fresh_dir.mkdir()
        sub_fresh = fresh_dir / "call_2.json"
        sub_fresh.write_text("{}", encoding="utf-8")

        stale_ts = time.time() - 7200
        os.utime(legacy_old, (stale_ts, stale_ts))
        os.utime(sub_old, (stale_ts, stale_ts))

        removed = c.prune_stale_pending(max_age_seconds=3600)
        self.assertEqual(removed, 2)
        self.assertFalse(legacy_old.exists())
        self.assertFalse(old_dir.exists())
        self.assertTrue(sub_fresh.exists())


class HookIsolationTests(_TempDataTestCase):
    def setUp(self):
        super().setUp()
        self.cp_a = c.session_control_path("conv-a")
        c.save_session(
            {
                "key": "u1@host-a:22",
                "endpoint": {"user": "u1", "host": "host-a", "port": 22},
                "cwd": "/srv/a",
                "home": "/home/u1",
                "routing": True,
                "forwards": [],
                "cwdFile": "/tmp/.agy-remote-cwd-test",
                "controlPath": self.cp_a,
            },
            "conv-a",
        )

    def test_pre_post_and_context_route_a_remotely_b_locally(self):
        art_a = str(Path(self._tmp.name) / "art-a")
        art_b = str(Path(self._tmp.name) / "art-b")

        res_a = hook.pre_tool(
            {
                "conversationId": "conv-a",
                "artifactDirectoryPath": art_a,
                "toolCall": {"id": "same-id", "name": "run_command", "args": {"CommandLine": "cd sub && pwd"}},
            }
        )
        res_b = hook.pre_tool(
            {
                "conversationId": "conv-b",
                "artifactDirectoryPath": art_b,
                "toolCall": {"id": "same-id", "name": "run_command", "args": {"CommandLine": "pwd"}},
            }
        )
        self.assertIsNotNone(res_a)
        self.assertEqual(res_a["decision"], "allow")
        self.assertIn("u1@host-a", res_a["overwrite"]["CommandLine"])
        self.assertIn("ControlPath=" + self.cp_a, res_a["overwrite"]["CommandLine"])
        self.assertIsNone(res_b)

        with mock.patch.object(c, "run_ssh", return_value=c.SshResult(0, b"/srv/a/sub\n", b"")) as mock_ssh:
            post_a = hook.post_tool(
                {
                    "conversationId": "conv-a",
                    "artifactDirectoryPath": art_a,
                    "result": "/srv/a/sub",
                    "toolCall": {"id": "same-id", "name": "run_command", "args": {}},
                }
            )
            post_b = hook.post_tool(
                {
                    "conversationId": "conv-b",
                    "artifactDirectoryPath": art_b,
                    "result": "/local",
                    "toolCall": {"id": "same-id", "name": "run_command", "args": {}},
                }
            )
        self.assertEqual(mock_ssh.call_count, 1)
        self.assertEqual(mock_ssh.call_args[1]["control_path"], self.cp_a)
        self.assertIn("/srv/a/sub", post_a["overwriteResult"])
        self.assertEqual(post_b, {})
        self.assertEqual(c.load_session("conv-a")["cwd"], "/srv/a/sub")
        self.assertIsNone(c.load_session("conv-b"))

        ctx_a = hook.context_step({"conversationId": "conv-a"})
        ctx_b = hook.context_step({"conversationId": "conv-b"})
        self.assertIn("u1@host-a:22", ctx_a["injectSteps"][0]["systemMessage"]["systemMessage"])
        self.assertEqual(ctx_b, {})

    def test_file_tools_pass_session_control_path(self):
        art_a = str(Path(self._tmp.name) / "art-a")
        with mock.patch.object(c, "remote_file_bytes", return_value=("file", b"hello\n")) as mock_get:
            pre = hook.pre_tool(
                {
                    "conversationId": "conv-a",
                    "artifactDirectoryPath": art_a,
                    "toolCall": {"id": "f-1", "name": "edit_file", "args": {"Path": "app.py"}},
                }
            )
        self.assertEqual(mock_get.call_args[1]["control_path"], self.cp_a)
        mirror = pre["overwrite"]["Path"]
        Path(mirror).write_bytes(b"updated\n")

        with mock.patch.object(c, "write_remote_file") as mock_put:
            post = hook.post_tool(
                {
                    "conversationId": "conv-a",
                    "artifactDirectoryPath": art_a,
                    "result": "Edited " + mirror,
                    "toolCall": {"id": "f-1", "name": "edit_file", "args": {"Path": mirror}},
                }
            )
        self.assertEqual(mock_put.call_args[1]["control_path"], self.cp_a)
        self.assertIn("/srv/a/app.py", post["overwriteResult"])

    def test_artifact_fallback_when_no_conversation_id(self):
        art_only = "/tmp/art-fallback-1"
        sid = hook.session_id({"artifactDirectoryPath": art_only})
        self.assertTrue(sid.startswith("art-"))
        self.assertEqual(sid, hook.session_id({"artifactDirectoryPath": art_only}))
        self.assertNotEqual(sid, hook.session_id({"artifactDirectoryPath": "/tmp/art-fallback-2"}))


class McpServerIsolationTests(_TempDataTestCase):
    def _call(self, msg):
        buf = io.StringIO()
        with mock.patch.object(sys, "stdout", buf):
            mcp_server.handle(msg)
        return json.loads(buf.getvalue().strip())

    def test_isolates_two_conversations_via_meta_and_control_path(self):
        calls = []

        def fake_run_ssh(ep, script, stdin=None, timeout=60, extra=None, control_path=None):
            calls.append({"host": ep["host"], "script": script, "extra": extra, "control_path": control_path})
            if script and "$HOME" in script:
                return c.SshResult(0, b"/home/u\n/srv/work\n", b"")
            return c.SshResult(0, b"", b"")

        with mock.patch.object(c, "run_ssh", side_effect=fake_run_ssh):
            r_a = self._call(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "remote",
                        "arguments": {"action": "connect", "target": "u@shared-box -p 2202"},
                        "_meta": {"antigravity.google/conversation_id": "conv-a"},
                    },
                }
            )
            self.assertFalse(r_a["result"]["isError"])

            r_b_status = self._call(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "remote",
                        "arguments": {"action": "status"},
                        "_meta": {"antigravity.google/conversation_id": "conv-b"},
                    },
                }
            )
            self.assertIn("Not connected", r_b_status["result"]["content"][0]["text"])

            r_b_conn = self._call(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "remote",
                        "arguments": {"action": "connect", "target": "u@shared-box -p 2202"},
                        "_meta": {"antigravity.google/conversation_id": "conv-b"},
                    },
                }
            )
            self.assertFalse(r_b_conn["result"]["isError"])

            cp_a = c.load_session("conv-a")["controlPath"]
            cp_b = c.load_session("conv-b")["controlPath"]
            self.assertNotEqual(cp_a, cp_b)

            # Shared config across sessions (notes/endpoints)
            self._call(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "remote",
                        "arguments": {"action": "note", "text": "gpu-1"},
                        "_meta": {"antigravity.google/conversation_id": "conv-a"},
                    },
                }
            )
            cfg_b = self._call(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "remote",
                        "arguments": {"action": "config"},
                        "_meta": {"antigravity.google/conversation_id": "conv-b"},
                    },
                }
            )
            self.assertIn("gpu-1", cfg_b["result"]["content"][0]["text"])

            # Disconnect conv-b only exits conv-b's ControlMaster and preserves conv-a
            self._call(
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {
                        "name": "remote",
                        "arguments": {"action": "off"},
                        "_meta": {"antigravity.google/conversation_id": "conv-b"},
                    },
                }
            )
            self.assertIsNone(c.load_session("conv-b"))
            self.assertIsNotNone(c.load_session("conv-a"))
            exit_calls = [x for x in calls if x["extra"] == ["-O", "exit"]]
            self.assertEqual(len(exit_calls), 1)
            self.assertEqual(exit_calls[0]["control_path"], cp_b)

    def test_resolve_session_id_fallbacks(self):
        self.assertEqual(
            mcp_server.resolve_session_id({"_session": "arg-s"}, {"antigravity.google/conversation_id": "meta-c"}),
            "meta-c",
        )
        self.assertEqual(mcp_server.resolve_session_id({"_session": "arg-s"}, {}), "arg-s")
        art_sid = mcp_server.resolve_session_id({}, {"antigravity.google/artifacts_dir": "/tmp/art-x"})
        self.assertTrue(art_sid.startswith("art-"))
        with mock.patch.dict(os.environ, {"AGY_SSH_REMOTE_SESSION": "env-s"}):
            self.assertEqual(mcp_server.resolve_session_id({}, {}), "env-s")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGY_SSH_REMOTE_SESSION", None)
            self.assertEqual(mcp_server.resolve_session_id({}, {}), "pid-%d" % os.getppid())


if __name__ == "__main__":
    unittest.main()
