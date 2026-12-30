"""Offline regression tests for the Windows adapter. Live acceptance runs separately."""

import os
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch
import tomllib
import install
import server
import windows_host

P = pathlib.Path


class SkillInstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = P(tmp.name).resolve()
        service = root / ".codex/harness-team"
        skills = root / ".agents/skills"
        self.windows = skills / "local-team-windows"
        self.legacy = skills / "local-team/SKILL.md"
        self.mac = skills / "local-team-mac/SKILL.md"
        self.enterContext(
            patch.multiple(
                install,
                HOME=root,
                DEST=service,
                CONFIG=root / ".codex/config.toml",
                SKILL_DEST=self.windows,
                SKILL=self.windows / "scripts/harness.py",
                BACKUPS=root / "backups",
                MARKER=service / ".local-team-win",
                MANIFEST=service / ".local-team-managed.json",
            )
        )
        install.atomic(self.mac, b"existing Mac skill")

    def tearDown(self):
        self.assertEqual(self.mac.read_bytes(), b"existing Mac skill")

    def test_clean_install_and_rollback(self):
        backup = install.synchronize()
        self.assertIn("name: local-team-windows\n", (self.windows / "SKILL.md").read_text("utf-8"))
        self.assertIn("$local-team-windows ", (self.windows / "agents/openai.yaml").read_text("utf-8"))
        self.assertTrue(install.SKILL.is_file())
        self.assertTrue((install.DEST / "skills/local-check/SKILL.md").is_file())
        self.assertFalse(self.legacy.exists())
        self.assertIsNone(install.synchronize())
        install.rollback(backup)
        self.assertFalse(install.SKILL.exists())
        self.assertFalse(install.CONFIG.exists())

    def test_upgrade_drops_retired_skill(self):
        record = {"skill/" + name: install.digest(b"old") for name in install.SKILL_FILES}
        install.atomic(install.MANIFEST, json.dumps(record).encode())
        backup = install.synchronize(skill_only=True)
        owned = json.loads(install.MANIFEST.read_bytes())
        self.assertEqual(set(owned), {"windows/" + name for name in install.SKILL_FILES})
        self.assertFalse(self.legacy.parent.exists())
        self.assertTrue(install.SKILL.is_file())
        self.assertFalse(install.CONFIG.exists())
        self.assertIsNone(install.synchronize(skill_only=True))
        install.rollback(backup)
        self.assertFalse(self.legacy.parent.exists())
        self.assertFalse(install.SKILL.exists())

    def test_old_backup_does_not_recreate_retired_skill(self):
        install.atomic(self.legacy, b"old")
        files = {"skill/SKILL.md": self.legacy, "windows/SKILL.md": self.windows / "SKILL.md"}
        backup = install.commit(files, {"skill/SKILL.md": None, "windows/SKILL.md": b"new"})
        install.rollback(backup)
        self.assertFalse(self.legacy.exists())
        self.assertFalse((self.windows / "SKILL.md").exists())

    def test_preserve_other_skills(self):
        install.atomic(self.legacy, b"custom local-team")
        install.synchronize(skill_only=True)
        self.assertEqual(self.legacy.read_bytes(), b"custom local-team")
        install.atomic(install.SKILL, b"edited")
        with self.assertRaises(RuntimeError):
            install.synchronize(skill_only=True)
        self.assertEqual(install.SKILL.read_bytes(), b"edited")


class Tests(unittest.TestCase):
    def test_gateway_selection(self):
        def entry(url, model="deepseek-flash"):
            return {
                "config": {
                    "api": {"baseUrl": url},
                    "modelOrder": [model],
                    "access": {"apiKey": "test-only"},
                }
            }

        rule = entry("http://192.168.10.7/v1/")
        unrelated = [
            entry("http://192.168.10.8/v1", "another-model"),
            entry("http://203.0.113.1/v1"),
            entry("http://127.0.0.1/v1"),
            entry("http://192.168.10.7/v1/extra"),
            entry("http://192.168.10.7@other/v1"),
        ]
        self.assertEqual(server.select_gateway([*unrelated, rule])[0], "192.168.10.7")
        with self.assertRaises(ValueError):
            server.select_gateway(unrelated)
        with self.assertRaises(ValueError):
            server.select_gateway([rule, entry("http://192.168.10.9/v1")])

    def test_wire(self):
        request = {
            "model": "deepseek-flash",
            "thinking": {"type": "enabled"},
            "max_tokens": 256000,
            "tools": [{"name": "calc"}],
            "messages": [{"role": "user", "content": "ok"}],
        }
        server.normalize(request)
        self.assertEqual(request["thinking"], {"type": "enabled", "budget_tokens": 8000})
        self.assertEqual(request["output_config"]["effort"], "high")
        self.assertEqual(request["reasoning_effort"], "high")
        self.assertEqual(len(request["tools"]), 1)
        with self.assertRaises(ValueError):
            server.normalize(dict(request, model="other"))

    def test_private_error(self):
        err = {
            "message": "1 validation error:\n{'msg':'Field required','input':'private sentence'}",
            "param": "body.thinking.enabled.budget_tokens",
        }
        self.assertEqual(
            server.problem(json.dumps({"error": err}).encode(), "sample"),
            "body.thinking.enabled.budget_tokens: Field required",
        )
        for text in (
            "private sentence",
            "sample",
            "Authorization: Bearer sample",
            "private sentence\ntimeout",
        ):
            r = server.problem(json.dumps({"error": {"message": text}}).encode(), "sample")
            self.assertNotIn("private", r)
            self.assertNotIn("sample", r)

    def test_catalog(self):
        tools = server.catalog()
        self.assertEqual([t["name"] for t in tools], server.TOOLS)
        for k in ("skills", "bridges", "depth", "timeout_seconds", "ports", "network"):
            self.assertIn(k, tools[0]["inputSchema"]["properties"])
        for k in ("agent_status", "agent_result", "agent_stop"):
            t = next(t for t in tools if t["name"] == k)
            self.assertIn("ids", t["inputSchema"]["properties"])
        for bad in ("../../dir", "../x", "x/y", "a*", "C:"):
            with self.assertRaises(ValueError):
                windows_host.names([bad])

    def test_paths(self):
        with tempfile.TemporaryDirectory() as t:
            src = P(t) / "src"
            out = P(t) / "out"
            out.mkdir()
            for directory in ["a/b", "node_modules/test", ".git", ".ssh", ".local-team-cache"]:
                (src / directory).mkdir(parents=True)
                (src / directory / "demo.py").write_text("print(1)")
            (src / ".env").write_text("excluded")
            arg = {"source": str(src), "include": ["."]}
            server.copy_inputs(arg, out)
            self.assertEqual(set(server.snapshot(out)), {"a/b/demo.py"})
            self.assertEqual([p.name for p in out.rglob("*") if p.is_file()], ["demo.py"])
            for bad in ("../", "a/../../", "a:tag", "C:\\", ".env", ".git/demo.py", ".ssh"):
                with self.subTest(bad=bad), self.assertRaises((ValueError, OSError)):
                    server.copy_inputs(dict(arg, include=[bad]), out)
            os.link(src / "a/b/demo.py", out / "duplicate")
            with self.assertRaises((ValueError, OSError)):
                server.snapshot(out)

    def test_config(self):
        orig = b'# keep\n[mcp_servers.other]\ncommand = "other"\n'
        new = install.toml_config(orig, install.DEST)
        self.assertTrue(new.startswith(orig))
        self.assertEqual(install.toml_config(new, install.DEST), new)
        self.assertEqual(tomllib.loads(new.decode())["mcp_servers"]["other"]["command"], "other")
        with self.assertRaises(RuntimeError):
            install.toml_config(orig + b'[mcp_servers.harness_team]\ncommand="different"\n', install.DEST)

    def test_rollback(self):
        with tempfile.TemporaryDirectory() as t:
            files = {"test": P(t) / "file", "new": P(t) / "new"}
            files["test"].write_bytes(b"old")
            with (
                patch.object(install, "BACKUPS", P(t) / "backup"),
                patch.object(install, "targets", return_value=files),
            ):
                data = {"test": b"next", "new": b"new"}
                backup = install.commit(files, data)
                self.assertIsNone(install.commit(files, data))
                files["test"].write_bytes(b"other")
                with self.assertRaises(RuntimeError):
                    install.rollback(backup)
                self.assertTrue(files["new"].exists())
                files["test"].write_bytes(b"next")
                install.rollback()
                self.assertFalse(files["new"].exists())
                self.assertEqual(files["test"].read_bytes(), b"old")

    def test_locks(self):
        import contextlib

        with tempfile.TemporaryDirectory() as t, patch.object(server, "ROOT", P(t)):
            for kind in ["primary", "inference"]:
                with contextlib.ExitStack() as resources:
                    for _ in range(8):
                        resources.enter_context(server.lock(kind, 8, seconds=0))
                    with self.assertRaises(ValueError):
                        resources.enter_context(server.lock(kind, 8, seconds=0))
                with server.lock(kind, 8, seconds=0):
                    pass
            with contextlib.ExitStack() as resources:
                ports = windows_host.reserve(resources, server.lock, 3)
                self.assertEqual(len(set(ports)), 3)


if __name__ == "__main__":
    unittest.main()
