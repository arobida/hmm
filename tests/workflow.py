#!/usr/bin/env python3
"""End-to-end tests of `hmm workflow`. `--binary PATH` uses a built one.

Every run gets a temporary HOME and XDG folders. `launchctl` and `systemctl` are fakes that only log
their arguments, so no job is ever loaded.
"""
import json
import os
from pathlib import Path
import plistlib
import pty
import select
import shutil
import signal
import subprocess
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402  the Home helper
import mcp  # noqa: E402  the build step

SHELLS = [s for s in ("/bin/zsh", "/bin/bash", "/opt/homebrew/bin/bash", "/opt/homebrew/bin/fish",
                      shutil.which("fish"), shutil.which("zsh")) if s and os.path.exists(s)]
SHELLS = list(dict.fromkeys(SHELLS))
HOSTILE = ["$(touch x)", "'; touch x", "a\nb; touch x", "`touch x`", "\\", "a'b\"c", "$HOME", "-n", "--", "",
           "*", "~", "=ls", "%s", "é \t\x1b[31m", "x\\'; touch x; '", "(touch x)", "{a,b}", "!!", "#c", "\x01f", "& touch x |"]


class Workflow(unittest.TestCase):
    def setUp(self):
        self.home = cli.Home()
        self.addCleanup(self.home.temporary.cleanup)
        self.dir = self.home.dir
        self.work = self.dir / "work"
        self.work.mkdir()
        fake = self.dir / "fake"
        fake.mkdir()
        self.calls = self.dir / "calls"
        for name in ("launchctl", "systemctl"):
            (fake / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.calls}"\n')
            (fake / name).chmod(0o755)
        self.home.env |= {"PATH": f"{fake}:/usr/bin:/bin", "SHELL": "/bin/bash", "LANG": "en_US.UTF-8",
                          "XDG_CONFIG_HOME": str(self.dir / "xdg"), "XDG_STATE_HOME": str(self.dir / "xstate")}
        self.assertEqual(shutil.which("launchctl", path=self.home.env["PATH"]), str(fake / "launchctl"))
        self.flows = self.dir / "xdg" / "hmm" / "workflows"

    def hmm(self, *args, code=0, env=None, input=b""):
        done = subprocess.run([cli.BINARY, "workflow", *args], input=input, capture_output=True, cwd=self.work,
                              env=self.home.env | (env or {}), timeout=30)
        out, err = done.stdout.decode(errors="replace"), done.stderr.decode(errors="replace")
        self.assertNotIn("blood failure", out + err)
        self.assertEqual(done.returncode, code, f"{args}: {out}{err}")
        return out + err

    def terminal(self, *args, answers=(), interrupt_on=None, env=None):
        """Runs on a pseudo terminal. Returns (exit status or -signal, output)."""
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.work)
            os.execve(cli.BINARY, [cli.BINARY, "workflow", *args], self.home.env | (env or {}))
        out, answers, end = b"", list(answers), time.time() + 20
        while time.time() < end:
            if select.select([fd], [], [], 0.05)[0]:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            if answers and answers[0][0].encode() in out:
                os.write(fd, answers.pop(0)[1].encode() + b"\n")
            if interrupt_on and interrupt_on.exists():
                time.sleep(0.2)
                os.write(fd, b"\x03")
                interrupt_on = None
        else:
            os.kill(pid, signal.SIGKILL)
        status = os.waitpid(pid, 0)[1]
        return os.waitstatus_to_exitcode(status), out.decode(errors="replace")

    def test_save_list_show_delete(self):
        self.hmm("save", "a", "echo one", "echo {{who=world}}")
        self.assertEqual(self.hmm("list"), "a\n")
        self.assertIn("2. echo {{who=world}}", self.hmm("show", "a"))
        file = self.flows / "a.json"
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(file.read_text()), {"shell": "bash", "steps": ["echo one", "echo {{who=world}}"]})
        self.hmm("save", "a", "echo two", code=1)
        self.hmm("save", "a", "--force", "echo two")
        for name in ("../x", "A", "-x", "a/b", ""):
            self.hmm("save", name, "echo", code=1)
        self.hmm("delete", "a")
        self.assertEqual(self.hmm("list"), "")

    def test_save_from_history(self):
        self.home.configure(secretsFilter=False)
        for n, command in enumerate(["echo first", "echo second", "hmm history", f"echo {cli.TOKEN}"]):
            self.home.record(command, start=f"{1700000000 + n}.000")
        # The secrets filter is on for workflows, whatever the config says.
        self.assertIn("refused", self.hmm("save", "a", "--last", "3", code=1))
        self.assertFalse((self.flows / "a.json").exists())
        ids = {row["command"]: row["id"] for row in self.home.history()}
        self.hmm("save", "b", "--id", ids["echo second"], "--id", ids["echo first"])
        self.assertEqual(json.loads((self.flows / "b.json").read_text())["steps"], ["echo second", "echo first"])
        self.hmm("save", "c", "--id", "nope", code=1)
        self.home.configure(historyFilter=["hmm", cli.TOKEN[:4]])
        self.assertIn("refused", self.hmm("save", "d", "--last", "1", code=1))

    def test_save_last_is_oldest_first(self):
        for n, command in enumerate(["echo first", "echo second", "hmm history", "echo third"]):
            self.home.record(command, start=f"{1700000000 + n}.000")
        self.hmm("save", "a", "--last", "3")
        self.assertEqual(json.loads((self.flows / "a.json").read_text())["steps"],
                         ["echo first", "echo second", "echo third"])

    def test_refused_at_save(self):
        self.assertIn("refused", self.hmm("save", "s", f"export T={cli.TOKEN}", code=1))
        for step in ['echo "{{v}}"', "echo '{{v}}'", "echo ${{v}}", "cat <<E\n{{v}}\nE", "echo $(( {{v}} ))",
                     "eval echo {{v}}", "sh -c {{v}}", "echo # {{v}}", "echo `echo {{v}}`", "[[ {{v}} -eq 1 ]]"]:
            self.assertIn("parameter", self.hmm("save", "u", "--", step, code=1), step)
        self.assertEqual(self.hmm("list"), "")

    def test_hostile_values_in_every_shell(self):
        self.assertGreaterEqual(len(SHELLS), 2)
        for shell in SHELLS:
            with self.subTest(shell):
                name = f"p{SHELLS.index(shell)}"
                self.hmm("save", name, "--", "printf '%s\\000' {{v}} > out", env={"SHELL": shell})
                for value in HOSTILE:
                    self.hmm("run", name, "--yes", f"v={value}", env={"SHELL": shell})
                    self.assertEqual((self.work / "out").read_bytes(), value.encode() + b"\0", (shell, value))
                    self.assertEqual(sorted(p.name for p in self.work.iterdir()), ["out"], (shell, value))

    def test_no_startup_files(self):
        (self.dir / "startup").write_text("echo STARTUP\n")
        for file in (".zshenv", ".bashrc", ".bash_profile"):
            shutil.copy(self.dir / "startup", self.dir / file)
        for shell in SHELLS:
            self.hmm("save", "a", "--force", "true", env={"SHELL": shell})
            out = self.hmm("run", "a", "--yes", env={"SHELL": shell, "BASH_ENV": str(self.dir / "startup")})
            self.assertNotIn("STARTUP", out, shell)

    def test_failed_step_stops_the_chain(self):
        self.hmm("save", "a", "touch one", "sh {{f=fail.sh}}", "touch three")
        (self.work / "fail.sh").write_text("exit 7\n")
        self.assertIn("step 2 of 3 failed with exit code 7", self.hmm("run", "a", "--yes", code=7))
        self.assertTrue((self.work / "one").exists())
        self.assertFalse((self.work / "three").exists())

    def test_dry_run_and_confirmation(self):
        self.hmm("save", "a", "touch {{n}}")
        self.assertIn("1. touch 'a b'", self.hmm("run", "a", "--dry-run", "n=a b"))
        self.assertIn("--yes", self.hmm("run", "a", "n=f", code=1))
        self.assertIn("no value", self.hmm("run", "a", "--yes", code=1))
        self.assertIn("no parameter", self.hmm("run", "a", "--yes", "m=1", code=1))
        code, out = self.terminal("run", "a", answers=[("Value for n", "typed"), ("[y/N]", "n")])
        self.assertEqual((code, list(self.work.iterdir())), (1, []), out)
        code, out = self.terminal("run", "a", answers=[("Value for n", "typed"), ("[y/N]", "y")])
        self.assertEqual((code, (self.work / "typed").exists()), (0, True), out)

    def test_ctrl_c_stops_step_and_chain(self):
        for shell in SHELLS:
            with self.subTest(shell):
                self.hmm("save", "a", "--force", "touch started; sleep 30; touch finished", "touch next",
                         env={"SHELL": shell})
                started = self.work / "started"
                started.unlink(missing_ok=True)
                begin = time.time()
                code, out = self.terminal("run", "a", "--yes", interrupt_on=started, env={"SHELL": shell})
                time.sleep(0.3)
                self.assertNotEqual(code, 0, out)
                self.assertLess(time.time() - begin, 10, out)
                self.assertEqual([p.name for p in self.work.iterdir()], ["started"], out)

    def test_edit(self):
        self.hmm("save", "a", "echo old")
        editor = self.dir / "editor"
        editor.write_text('#!/bin/sh\nsed -i.bak "s/old/$WORD/" "$1" && rm "$1.bak"\n')
        editor.chmod(0o755)
        self.hmm("edit", "a", env={"EDITOR": str(editor), "WORD": cli.TOKEN}, code=1)
        self.assertIn("echo old", self.hmm("show", "a"))
        (self.flows / ".a.edit.json").unlink()
        self.hmm("edit", "a", env={"EDITOR": str(editor), "WORD": "new"})
        self.assertIn("echo new", self.hmm("show", "a"))
        self.assertEqual(sorted(p.name for p in self.flows.iterdir()), ["a.json"])

    def test_schedule_and_log(self):
        self.hmm("save", "a", "echo out {{v}}", f"echo {cli.TOKEN[:4]}$SUFFIX", "exit 3", "echo never")
        args = ("schedule", "a", "--daily", "07:30", "v=a <b> & c")
        self.assertIn("terminal", self.hmm(*args, code=1))
        self.assertIn("missing v", self.hmm("schedule", "a", "--every", "30m", code=1))
        self.assertIn("control", self.hmm("schedule", "a", "--every", "30m", "v=x\ny", code=1))
        self.assertIn("refused", self.hmm("schedule", "a", "--every", "30m", f"v={cli.TOKEN}", code=1))
        code, out = self.terminal(*args, answers=[("[y/N]", "n")])
        self.assertEqual((code, self.calls.exists()), (1, False), out)
        code, out = self.terminal(*args, answers=[("[y/N]", "y")])
        self.assertEqual(code, 0, out)
        if sys.platform == "darwin":
            file = self.dir / "Library/LaunchAgents/hmm.workflow.a.plist"
            self.assertEqual(subprocess.run(["plutil", "-lint", str(file)], capture_output=True).returncode, 0)
            job = plistlib.loads(file.read_bytes())
            self.assertEqual(job["StartCalendarInterval"], {"Hour": 7, "Minute": 30})
            argv, env = job["ProgramArguments"], job["EnvironmentVariables"]
            self.assertTrue(os.path.isabs(argv[0]))
            self.assertEqual(argv[1:], ["workflow", "run", "a", "--scheduled", "--dir", str(self.work), "v=a <b> & c"])
            self.assertIn(f"launchctl load -w {file}", self.calls.read_text())
            # What launchd would run, with only the environment of the file.
            done = subprocess.run(argv, env=env | {"SUFFIX": cli.TOKEN[4:]}, cwd="/", capture_output=True, timeout=30)
            self.assertEqual((done.returncode, done.stdout), (3, b""), done.stderr)
        else:
            file = self.dir / "xdg/systemd/user/hmm-workflow-a.timer"
            self.assertIn("OnCalendar=*-*-* 07:30:00", file.read_text())
            self.hmm("run", "a", "--scheduled", "v=a <b> & c", env={"SUFFIX": cli.TOKEN[4:]}, code=3)
        log = self.dir / "state" / "workflows" / "a.log"
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        text = self.hmm("log", "a")
        for wanted in ("start ", "out a <b> & c", "***", "exit 3"):
            self.assertIn(wanted, text)
        for hidden in (cli.TOKEN, "never"):
            self.assertNotIn(hidden, text)
        self.assertEqual([p.name for p in log.parent.iterdir()], ["a.log"])
        self.hmm("delete", "a")
        self.assertFalse(file.exists())
        self.assertIn("unload" if sys.platform == "darwin" else "disable", self.calls.read_text())


if __name__ == "__main__":
    # A shell starts background jobs with SIGINT ignored, and the Ctrl-C test's children would inherit that.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    mcp.main("__main__")
