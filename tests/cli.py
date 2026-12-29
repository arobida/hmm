#!/usr/bin/env python3
"""End-to-end tests of the real `hmm` binary. `--binary PATH` uses a built one; without it one is built.

Every run gets an environment with only a temporary HOME, HMM_DB and HMM_CONFIG, so no file of the user is used.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
BINARY = None
# Built in two parts so that secret scanners do not flag this file.
TOKEN = "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789"
MODEL = Path(os.environ.get("HMM_BENCH_MODEL", Path.home() / "Dev/Apps/smcli/Models/blink-shell"))


class Home:
    def __init__(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="hmm-cli-")
        self.dir = Path(self.temporary.name).resolve()
        self.db = self.dir / "state" / "history.db"
        self.config = self.dir / "config.json"
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(self.dir), "HMM_DB": str(self.db), "HMM_CONFIG": str(self.config)}

    def run(self, *args, code=0, input=b"", env=None):
        done = subprocess.run([BINARY, *args], input=input, capture_output=True, env=self.env | (env or {}), timeout=20)
        out, err = done.stdout.decode(), done.stderr.decode()
        assert done.returncode == code, f"{args}: exit {done.returncode}, not {code}: {out}{err}"
        assert "blood failure" not in out + err, err
        if code:
            assert err.startswith("hmm: ") and err.count("\n") == 1, f"{args}: {err!r}"
        return out if code == 0 else err

    def record(self, command, directory="/tmp", exit_code="0", expanded="", start="1700000000.000", code=0, session="s1"):
        return self.run("record", "zsh", session, directory, exit_code, exit_code, start, start,
                        input=f"{expanded}\n{command}\n".encode(), code=code)

    def history(self):
        return json.loads(self.run("history", "--json"))

    def commands(self):
        return [row["command"] for row in self.history()]

    def configure(self, **values):
        self.config.write_text(json.dumps(values))

    def files(self):
        return b"".join(p.read_bytes() for p in self.db.parent.glob(self.db.name + "*"))


class Cli(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.temporary.cleanup)

    def test_database_is_private_in_an_open_folder(self):
        self.home.db.parent.mkdir(parents=True, exist_ok=True)
        self.home.db.parent.chmod(0o755)
        self.home.record("echo one")
        self.assertEqual(self.home.db.stat().st_mode & 0o777, 0o600)

    def test_record_then_history(self):
        home = self.home
        self.assertEqual(home.history(), [])
        self.assertEqual(home.run("history"), "")
        self.assertFalse(home.db.exists())
        home.record("echo one", start="1700000000.000")
        home.record('printf "é 漢"\nsecond\tline\x1b[2J\n', exit_code="3", start="1700000001.250")
        home.record("ll", expanded="ls -l", start="1700000002")
        rows = home.history()
        self.assertEqual([r["command"] for r in rows], ["ll", 'printf "é 漢"\nsecond\tline\x1b[2J\n', "echo one"])
        self.assertEqual(rows[0]["expandedCommand"], "ls -l")
        self.assertEqual(rows[1]["exitCode"], 3)
        self.assertEqual(rows[1]["pipestatus"], [3])
        self.assertEqual(rows[1]["timestamp"], "2023-11-14T22:13:21.250Z")
        for key in ("user", "host", "session", "shell", "directory", "runCount", "id", "durationMs"):
            self.assertIn(key, rows[2])
        self.assertRegex(rows[2]["id"], r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
        plain = home.run("history", "--limit", "2")
        self.assertEqual(plain.count("\n"), 2)
        self.assertNotIn("\x1b", plain)
        self.assertIn('printf "é 漢"\\nsecond\\tline\\x1b[2J\\n', plain)
        self.assertEqual(home.db.parent.stat().st_mode & 0o777, 0o700)

    def test_empty_start_means_now(self):
        self.home.record("echo now", start="")
        self.assertGreater(self.home.history()[0]["timestamp"], "2026-")

    def test_filtered_commands_and_secrets(self):
        home = self.home
        home.configure(historyFilter=["^private"], cwdFilter=["^/hidden"])
        home.record(" spaced")
        home.record("private thing")
        home.record("echo ok", directory="/hidden/x")
        home.record(f"export T={TOKEN}")
        home.record("short", expanded="private expansion")
        self.assertEqual(home.commands(), [])
        self.assertIn("invalid value", home.record("echo bad", directory="relative", code=1))

    def test_bad_config_is_reported(self):
        self.home.config.write_text("{")
        self.assertIn("bad config", self.home.record("echo", code=1))
        self.home.configure(historyFilter=["("])
        self.assertIn("historyFilter", self.home.record("echo", code=1))

    def test_parallel_records_on_a_new_database(self):
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda i: self.home.record(f"echo {i}"), range(8)))
        self.assertEqual(sorted(self.home.commands()), [f"echo {i}" for i in range(8)])

    def test_parallel_upgrade_of_a_version_1_database(self):
        home = self.home
        home.record("echo old")
        db = sqlite3.connect(home.db)
        db.executescript("drop table command_selections; drop table file_selections; drop index commands_by_session; pragma user_version = 1;")
        db.close()
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda i: home.record(f"echo {i}"), range(16)))
        db = sqlite3.connect(home.db)
        self.assertEqual(db.execute("pragma user_version").fetchone()[0], 2)
        self.assertEqual(db.execute("pragma integrity_check").fetchone()[0], "ok")
        self.assertEqual(db.execute("select count(*) from commands").fetchone()[0], 17)
        db.execute("select count(*) from command_selections, file_selections")
        db.close()

    def test_suggest_and_context(self):
        home = self.home
        self.assertEqual(home.run("suggest", "--json", "--dir", str(home.dir)), "[]\n")
        project = home.dir / "project"
        (project / "a" / "b").mkdir(parents=True)
        (project / "Makefile").write_text("docs:\n\ttouch NEVER\n")
        (home.dir / "link").symlink_to(project / "a" / "b")
        home.record("echo here\x1b[2J", directory=str(project))
        home.record("ls", directory=str(project), start="1700000001")
        rows = json.loads(home.run("suggest", "echo", "--json", "--dir", str(project)))
        self.assertEqual([r["command"] for r in rows], ["echo here\x1b[2J"])
        self.assertEqual(rows[0]["runsHere"], 1)
        self.assertEqual(sorted(rows[0]), ["command", "lastExitCode", "lastRun", "runs", "runsHere", "score", "why"])
        self.assertEqual(home.run("suggest", "echo", "--dir", str(project)), "echo here^[[2J\n")
        self.assertEqual(home.run("suggest", "make", "--dir", str(home.dir / "link")), "make -C ../.. docs\n")
        self.assertFalse((project / "NEVER").exists())
        context = json.loads(home.run("context", "--json", "--dir", str(project)))
        self.assertEqual(context["projects"][0]["scripts"], {"Makefile": ["docs"]})
        self.assertIn("project    ", home.run("context", "--dir", str(project)))
        home.env["HMM_RANKING_OFF"] = "script,nope"
        self.assertIn("nope", home.run("suggest", "--dir", str(project), code=1))

    def test_import_smcli_twice(self):
        home = self.home
        source = home.dir / ".local/state/smcli/history.db"
        source.parent.mkdir(parents=True)
        db = sqlite3.connect(source)
        db.executescript("""
            create table sessions (id text primary key, user text, host text, shell text);
            create table commands (id integer primary key, session text, started_at real, duration_ms integer,
                directory text, command text, exit_code integer, uuid text, deleted_at real, author text,
                intent text, flags text, pipestatus text, expanded_command text);
            insert into sessions values ('a', 'u', 'h', 'zsh'), ('b', 'u', 'h', 'zsh');
            pragma user_version = 9;
        """)
        add = "insert into commands (session, started_at, directory, command, exit_code, expanded_command) values (?, ?, '/x', ?, 0, ?)"
        db.executemany(add, [("a", 1, "ls", None), ("b", 2, f"echo {TOKEN}", None), ("b", 3, "t", f"echo {TOKEN}")])
        db.commit()
        db.close()
        before = source.read_bytes()
        self.assertEqual(home.run("import", "smcli"), "read 3, added 1, skipped 0, pruned 2\n")
        self.assertEqual(home.run("import", "smcli"), "read 3, added 0, skipped 1, pruned 2\n")
        self.assertEqual(home.commands(), ["ls"])
        self.assertNotIn(TOKEN.encode(), home.files())
        self.assertEqual(source.read_bytes(), before)
        other = Home()
        self.addCleanup(other.temporary.cleanup)
        self.assertIn("read 3, added 1", other.run("import", "smcli", env={"SMCLI_DB": str(source)}))

    def test_import_atuin_and_jsonl(self):
        home = self.home
        source = home.dir / "data" / "atuin" / "history.db"
        source.parent.mkdir(parents=True)
        db = sqlite3.connect(source)
        db.executescript("""
            create table history (id text, timestamp integer, duration integer, exit integer, command text,
                cwd text, session text, hostname text, deleted_at integer);
            insert into history values ('a', 1700000000000000000, 1000000, 0, 'git status', '/tmp', 's', 'h:u', null);
        """)
        db.commit()
        db.close()
        env = {"XDG_DATA_HOME": str(home.dir / "data")}
        home.record("old")
        self.assertEqual(home.run("import", "atuin", env=env), "read 1, added 1, skipped 0, pruned 0\n")
        self.assertEqual(home.run("import", "atuin", env=env), "read 1, added 0, skipped 1, pruned 0\n")
        self.assertEqual(len(home.commands()), 2)
        home.run("import", "atuin", "--replace", str(source))
        self.assertEqual(home.commands(), ["git status"])
        other = Home()
        self.addCleanup(other.temporary.cleanup)
        home.record("echo exported")
        export = home.dir / "export.json"
        export.write_text(json.dumps([r for r in home.history() if r["command"] == "echo exported"]))
        self.assertEqual(other.run("import", "jsonl", str(export)), "read 1, added 1, skipped 0, pruned 0\n")
        self.assertEqual(other.run("import", "jsonl", str(export)), "read 1, added 0, skipped 1, pruned 0\n")

    def test_prune_erases_the_text(self):
        home = self.home
        home.configure(secretsFilter=False)
        home.record("ls", session="keep")
        home.record(f"echo {TOKEN}", session="gone")
        home.record("tool", expanded=f"tool --key {TOKEN}", session="gone")
        self.assertIn(TOKEN.encode(), home.files())
        home.configure()
        dry = home.run("prune", "--dry-run")
        self.assertEqual(dry, "echo ***\ntool\nwould prune 2 commands, 0 picks\n")
        self.assertEqual(len(home.commands()), 3)
        self.assertEqual(home.run("prune"), "pruned 2 commands, 0 picks\n")
        self.assertEqual(home.commands(), ["ls"])
        self.assertNotIn(TOKEN.encode(), home.files())
        db = sqlite3.connect(home.db)
        self.assertEqual(db.execute("select id from sessions").fetchall(), [("keep",)])
        self.assertEqual(db.execute("pragma integrity_check").fetchone(), ("ok",))
        db.close()

    def search(self, *args):
        home = self.home
        done = subprocess.run([BINARY, "search", *args], capture_output=True, env=home.env, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(b"blood failure", done.stderr)
        return done.stdout.decode(), done.stderr.decode()

    def test_search_without_a_model(self):
        home = self.home
        self.assertEqual(self.search("docker"), ("No matching commands.\n", ""))
        self.assertEqual(self.search("--json"), ("[]\n", ""))
        home.configure(potionPath=str(home.dir / "none"))
        home.record("docker ps", directory="/tmp")
        home.record('printf "\x1b[2J" docker', exit_code="3", start="1700000001.000")
        home.record("hmm search docker", start="1700000002.000")
        out, err = self.search("docker")
        self.assertEqual(err.count("\n"), 1, err)
        self.assertIn("keyword matches only", err)
        self.assertIn("docker ps", out)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("hmm search", out)
        hits = json.loads(self.search("docker", "--json", "--command", "docker")[0])
        self.assertEqual([h["command"] for h in hits], ["docker ps"])
        self.assertEqual(hits[0]["lastRun"], "2023-11-14T22:13:20Z")
        self.assertEqual((hits[0]["runs"], hits[0]["source"], hits[0]["lastDirectory"]), (1, "captured", "/tmp"))
        self.assertEqual(json.loads(self.search("--json", "--since", "1h")[0]), [])
        self.assertEqual(len(json.loads(self.search("--json", "--before", "2023-11-15")[0])), 2)
        self.assertEqual((home.dir / ".cache" / "hmm").stat().st_mode & 0o777, 0o700)
        home.run("search", "--since", "soon", code=1)
        home.run("search", "--limit", "0", code=2)
        self.assertEqual(json.loads(home.run("indexes", "--json")), [])
        health = subprocess.run([BINARY, "health", "--json"], capture_output=True, env=home.env, timeout=20)
        self.assertEqual(health.returncode, 1)
        self.assertEqual({c["name"]: c["ok"] for c in json.loads(health.stdout)}["database"], True)

    @unittest.skipUnless(MODEL.is_dir(), "no dense model on this machine")
    def test_cache_follows_the_history(self):
        home = self.home
        home.configure(potionPath=str(MODEL), secretsFilter=False)
        home.record("docker compose up -d")
        home.record("ls -la", start="1700000001.000")
        out, err = self.search("start the containers")
        self.assertEqual(err, "")
        self.assertIn("docker compose up -d", out)
        cache = home.dir / ".cache" / "hmm"
        rows = lambda: [int.from_bytes(p.read_bytes()[16:24], "little") for p in cache.glob("dense-*.vec")]
        self.assertEqual(rows(), [2])
        home.record(f"echo {TOKEN}", start="1700000002.000")
        self.search("echo")
        self.assertEqual(rows(), [3])
        size = sum(p.stat().st_size for p in cache.iterdir())
        home.configure(potionPath=str(MODEL))
        home.run("prune")
        self.assertEqual(rows(), [2])
        self.assertLess(sum(p.stat().st_size for p in cache.iterdir()), size)
        (cache / "dense-1.vec").write_bytes((next(cache.glob("dense-*.vec"))).read_bytes())
        (cache / "dense-2.vec").write_bytes(b"not written by hmm")
        (cache / "notes.txt").write_text("keep")
        listed = json.loads(home.run("indexes", "--prune", "--json"))
        self.assertEqual(sorted(e["removed"] for e in listed), [False, True])
        self.assertEqual(len(list(cache.iterdir())), 3)
        self.assertEqual(home.run("reindex"), "reindexed 2 commands\n")

    def test_help_version_and_usage(self):
        home = self.home
        self.assertIn("hmm COMMAND", home.run("help"))
        for command in ("record", "shell-init", "history", "import", "prune", "search", "reindex", "indexes", "health"):
            self.assertIn(f"usage: hmm {command}", home.run(command, "--help"))
        self.assertEqual(home.run("--version"), "hmm 0.1.0\n")
        for args in ((), ("context", "x"), ("history", "--limit", "x"), ("shell-init", "sh"), ("record",), ("prune", "-n")):
            home.run(*args, code=2)
        for shell in ("zsh", "bash", "fish"):
            self.assertIn(BINARY, home.run("shell-init", shell))

    def test_expected_errors(self):
        home = self.home
        bare = {"HOME": "", "HMM_DB": "", "HMM_CONFIG": ""}
        self.assertIn("HOME", home.run("history", code=1, env=bare))
        home.run("import", "jsonl", str(home.dir / "none"), code=1)
        home.run("import", "smcli", str(home.dir / "none"), code=1)
        locked = home.dir / "locked.json"
        locked.write_text("[]")
        locked.chmod(0)
        home.run("import", "jsonl", str(locked), code=1)
        home.record("ls")
        self.assertIn("itself", home.run("import", "smcli", str(home.db), code=1))
        link = home.dir / "link.db"
        link.symlink_to(home.db)
        home.run("import", "atuin", str(link), code=1)

    def test_locked_corrupt_and_newer_database(self):
        home = self.home
        home.record("ls")
        db = sqlite3.connect(home.db, isolation_level=None)
        db.execute("begin immediate")
        self.assertIn("locked", home.record("echo", code=1))
        db.execute("rollback")
        db.execute("pragma user_version = 99")
        db.close()
        self.assertIn("newer", home.run("history", code=1))
        for junk in (b"junk", b"junk" * 4096):
            home.db.write_bytes(junk)
            for extra in home.db.parent.glob(home.db.name + "-*"):
                extra.unlink()
            home.run("history", code=1)
            home.record("echo", code=1)
            home.run("prune", code=1)

    def test_closed_stdout_pipe(self):
        home = self.home
        rows = [{"command": f"echo {i} " + "x" * 200, "directory": "/", "timestamp": "2023-01-01T00:00:00Z",
                 "session": "s", "shell": "zsh", "user": "u", "host": "h", "exitCode": 0} for i in range(2000)]
        source = home.dir / "many.json"
        source.write_text(json.dumps(rows))
        home.run("import", "jsonl", str(source))
        self.assertNotIn("id", home.history()[0])
        for args in (["history"], ["history", "--json"]):
            run = subprocess.Popen([BINARY, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=home.env)
            run.stdout.read(10)
            run.stdout.close()
            error = run.stderr.read()
            run.stderr.close()
            run.wait(timeout=20)
            self.assertNotIn(b"blood failure", error)
            self.assertIn(run.returncode, (0, -13), error)

    def test_init_writes_keys_that_shell_init_binds(self):
        home = self.home
        self.assertNotIn("_hmm_bind ", home.run("shell-init", "zsh"))
        out = home.run("init", "--keys", "ctrl-r,up")
        self.assertIn("shell-init", out)
        self.assertFalse(list(home.dir.glob(".*rc")), "init edited a startup file")
        saved = json.loads(home.config.read_text())
        self.assertEqual((saved["ctrlRKey"], saved["upKey"], saved["leftKey"]), (True, True, False))
        self.assertIn("(( 1 )) && _hmm_bind $_hmm_keymap '^R'", home.run("shell-init", "zsh"))
        home.run("init", "--keys", "none")
        self.assertNotIn("_hmm_bind ", home.run("shell-init", "zsh"))
        home.run("init", "--keys", "hyper", code=1)
        # Without a terminal nothing is asked, so nothing can hang.
        home.run("init", "--keys", code=1)
        self.assertIn("shell-init", home.run("init"))

    def test_init_keeps_a_symlinked_config(self):
        home = self.home
        real = home.dir / "dotfiles.json"
        real.write_text("{}")
        home.config.symlink_to(real)
        home.run("init", "--keys", "up")
        self.assertTrue(home.config.is_symlink())
        self.assertTrue(json.loads(real.read_text())["upKey"])

    def test_pick_without_a_terminal_fails_without_output(self):
        done = subprocess.run([BINARY, "pick"], capture_output=True, env=self.home.env, timeout=20, start_new_session=True)
        self.assertEqual((done.returncode, done.stdout), (1, b""))
        self.assertTrue(done.stderr.startswith(b"hmm: "), done.stderr)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary")
    options, rest = parser.parse_known_args()
    with tempfile.TemporaryDirectory(prefix="hmm-build-") as build:
        if options.binary:
            BINARY = str(Path(options.binary).resolve())
        else:
            BINARY = str(Path(build).resolve() / "hmm")
            subprocess.run(["blood", "build", "--release", "-o", BINARY], cwd=ROOT, check=True, capture_output=True)
        # Each test has its own home, so they run in parallel.
        tests = list(unittest.defaultTestLoader.loadTestsFromTestCase(Cli))

        def run(test):
            result = unittest.TestResult()
            test.run(result)
            return test.id(), result.failures + result.errors

        with ThreadPoolExecutor(8) as pool:
            failed = 0
            for name, problems in pool.map(run, tests):
                for _, trace in problems:
                    print(f"FAIL {name}\n{trace}")
                    failed += 1
        print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
