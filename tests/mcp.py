#!/usr/bin/env python3
"""A real MCP conversation with `hmm mcp` over stdio. `--binary PATH` uses a built one.

Every run gets a temporary HOME, HMM_DB and HMM_CONFIG, so no file of the user is used.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402  the Home helper and the build step

TOOLS = ["find_command_example", "project_context", "search_history", "suggest_commands"]
SECRET = cli.TOKEN


def request(number, method, params=None):
    return {"jsonrpc": "2.0", "id": number, "method": method, "params": params or {}}


class Mcp(unittest.TestCase):
    def setUp(self):
        self.home = cli.Home()
        self.addCleanup(self.home.temporary.cleanup)
        self.home.env["XDG_CACHE_HOME"] = str(self.home.dir / "cache")
        self.work = self.home.dir / "work"
        self.hidden = self.home.dir / "hidden-client"
        self.work.mkdir()
        self.hidden.mkdir()
        (self.work / "package.json").write_text('{"name":"demo","scripts":{"build":"echo CONTENTS-OF-SCRIPT"}}')
        # Stored while nothing filters: a secret, a private command, a private folder.
        self.home.configure(secretsFilter=False)
        for n, (command, folder, expanded) in enumerate([
            ("git status", self.work, ""),
            ("git push origin main", self.work, ""),
            (f"git clone https://{SECRET}@example.com/r", self.work, ""),
            ("git config private.key hunter2", self.work, ""),
            ("git log --hidden-only", self.hidden, ""),
            ("gpo", self.work, f"git push {SECRET}"),
        ]):
            self.home.record(command, directory=str(folder), expanded=expanded, start=f"{1700000000 + n}.000")
        self.home.configure(agentAccess=True, secretsFilter=False, historyFilter=["private"], cwdFilter=["hidden-client"])

    def talk(self, messages, raw=b"", code=0):
        lines = [request(0, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                          "clientInfo": {"name": "test", "version": "1"}}),
                 {"jsonrpc": "2.0", "method": "notifications/initialized"}, *messages]
        data = raw + b"".join(json.dumps(m).encode() + b"\n" for m in lines)
        done = subprocess.run([cli.BINARY, "mcp"], input=data, capture_output=True, env=self.home.env,
                              cwd=self.work, timeout=30)
        self.assertEqual(done.returncode, code, done.stderr)
        self.assertNotIn(b"blood failure", done.stderr)
        # Stdout holds only protocol messages.
        replies = [json.loads(line) for line in done.stdout.splitlines()]
        for reply in replies:
            self.assertEqual(reply["jsonrpc"], "2.0")
        return replies, done.stdout.decode()

    def call(self, name, arguments):
        replies, out = self.talk([request(1, "tools/call", {"name": name, "arguments": arguments})])
        reply = [r for r in replies if r.get("id") == 1][0]
        for hidden in (SECRET, "private.key", "hunter2", "hidden-only", "hidden-client", "CONTENTS-OF-SCRIPT", "historyFilter"):
            self.assertNotIn(hidden, out)
        return reply

    def commands(self, name, arguments):
        result = self.call(name, arguments)["result"]
        self.assertFalse(result.get("isError"), result)
        self.assertIn("untrusted", result["structuredContent"]["note"])
        return [row["command"] for row in result["structuredContent"]["results"]]

    def test_initialize_and_list(self):
        replies, _ = self.talk([request(1, "tools/list")])
        self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "hmm")
        tools = replies[1]["result"]["tools"]
        self.assertEqual(sorted(t["name"] for t in tools), TOOLS)
        for tool in tools:
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertEqual(tool["inputSchema"]["type"], "object")
        for tool in tools:
            if tool["name"] in ("search_history", "suggest_commands"):
                self.assertIn("untrusted", tool["description"])

    def test_search_filters_old_rows(self):
        found = self.commands("search_history", {"query": "git", "limit": 50})
        self.assertEqual(sorted(found), ["git push origin main", "git status"])
        self.assertEqual(len(self.commands("search_history", {"query": "git", "limit": 1})), 1)

    def test_suggest_filters_old_rows(self):
        found = self.commands("suggest_commands", {"directory": str(self.work), "limit": 50})
        self.assertEqual(sorted(found), ["git push origin main", "git status"])
        self.assertEqual(self.commands("suggest_commands", {"directory": str(self.work), "prefix": "git pu"}),
                         ["git push origin main"])

    def test_a_new_filter_applies_at_once(self):
        self.home.configure(agentAccess=True, historyFilter=["private", "git"], cwdFilter=["hidden-client"])
        self.assertEqual(self.commands("search_history", {"query": "git"}), [])

    def test_project_context(self):
        result = self.call("project_context", {"directory": str(self.work)})["result"]
        self.assertFalse(result.get("isError"), result)
        self.assertEqual(result["structuredContent"]["projects"][0]["name"], "demo")
        for folder in (str(self.hidden), "relative"):
            replies, _ = self.talk([request(1, "tools/call", {"name": "project_context", "arguments": {"directory": folder}})])
            self.assertTrue(replies[1]["result"]["isError"])

    def test_examples(self):
        if not (Path(cli.BINARY).parent / "data").exists() and not (Path(cli.BINARY).parent.parent / "share/hmm").exists():
            shutil.copytree(cli.ROOT / "data", Path(cli.BINARY).parent / "data")
        result = self.call("find_command_example", {"program": "tar", "query": "extract", "limit": 3})["result"]
        self.assertFalse(result.get("isError"), result)
        rows = result["structuredContent"]["results"]
        self.assertTrue(0 < len(rows) <= 3, rows)
        self.assertTrue(all(row["template"].startswith("tar") for row in rows), rows)

    def test_bad_input(self):
        for name, arguments in [("search_history", {}), ("search_history", {"query": 5}),
                                ("search_history", {"query": "x" * 2000}), ("search_history", {"query": "g", "extra": 1}),
                                ("suggest_commands", {"directory": "../x"}), ("find_command_example", {})]:
            reply = self.call(name, arguments)
            self.assertTrue("error" in reply or reply["result"]["isError"], (name, arguments, reply))
        replies, _ = self.talk([request(1, "tools/call", {"name": "run_command", "arguments": {}}),
                                request(2, "no/such"), request(3, "ping")],
                               raw=b"not json\n[1]\n\x00\xff\n" + b"A" * 300_000 + b"\n")
        by_id = {r["id"]: r for r in replies if r.get("id") is not None}
        self.assertIn("error", by_id[1])
        self.assertEqual(by_id[2]["error"]["code"], -32601)
        self.assertIn("result", by_id[3])
        self.assertGreaterEqual(sum(1 for r in replies if r.get("id") is None and "error" in r), 3)

    def test_access_is_off_by_default(self):
        for config in ({}, {"agentAccess": False}):
            self.home.configure(**config)
            done = subprocess.run([cli.BINARY, "mcp"], input=json.dumps(request(0, "initialize")).encode() + b"\n",
                                  capture_output=True, env=self.home.env, timeout=30)
            self.assertEqual((done.returncode, done.stdout), (1, b""), done.stderr)
            self.assertIn(b"agentAccess", done.stderr)


def main(suite):
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary")
    options, rest = parser.parse_known_args()
    with tempfile.TemporaryDirectory(prefix="hmm-build-") as build:
        if options.binary:
            cli.BINARY = str(Path(options.binary).resolve())
        else:
            cli.BINARY = str(Path(build).resolve() / "hmm")
            subprocess.run(["blood", "build", "--release", "-o", cli.BINARY], cwd=cli.ROOT, check=True, capture_output=True)
        unittest.main(module=suite, argv=[sys.argv[0], *rest])


if __name__ == "__main__":
    main("__main__")
