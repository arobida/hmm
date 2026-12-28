#!/usr/bin/env python3
"""Run the hooks from `hmm shell-init` in real interactive shells on pseudo-terminals.

A fake `hmm` logs what the hooks send. Every shell gets an empty environment with a temporary HOME, ZDOTDIR
and HISTFILE, so no startup file or history of the user is read. `--binary PATH` takes the hooks from
`PATH shell-init SHELL`; without it a wrapper around shell.blood is built.
"""
import argparse
import contextlib
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
VARIANTS = {
    "zsh": ("zsh", ["/bin/zsh", "/opt/homebrew/bin/zsh", "/usr/bin/zsh"]),
    "bash3.2-debug": ("bash", ["/bin/bash"]),
    "bash5-ps0": ("bash", ["/opt/homebrew/bin/bash", "/usr/local/bin/bash"]),
    "bash5-preexec": ("bash", ["/opt/homebrew/bin/bash", "/usr/local/bin/bash"]),
    "fish": ("fish", ["/opt/homebrew/bin/fish", "/usr/local/bin/fish", "/usr/bin/fish"]),
}
WRAPPER = """namespace hmm

pub fn main() fails { std.sys.IoError, ShellError } {
    provide { std.sys.Host } {
        let a = std.os.args()
        let out = shell_init(a[0], a[1], Config {}, "/nonexistent")?
        std.sys.Stdio.write_out(std.bytes.of_str(out).view_of())?
    }
}
"""
FAKE = """#!{python}
import json, os, sys, time
data = sys.stdin.buffer.read().decode("utf-8", "replace")
time.sleep(float(os.environ.get("FAKE_DELAY", "0")))
log = {log!r}
name = os.path.join(log, "%020d-%d" % (time.time_ns(), os.getpid()))
with open(name + ".tmp", "w") as out:
    json.dump({{"argv": sys.argv[1:], "stdin": data}}, out)
os.rename(name + ".tmp", name + ".json")
"""

# Stands in for bash-preexec: a DEBUG trap for preexec_functions and BP_PIPESTATUS for precmd_functions.
BASH_PREEXEC = r"""
bash_preexec_imported=defined
preexec_functions=()
precmd_functions=(user_hook)
__bp_armed=0
__bp_status() { return "$1"; }
__bp_precmd() {
    local status=$? codes=("${PIPESTATUS[@]}") f
    BP_PIPESTATUS=("${codes[@]}")
    __bp_armed=0
    for f in "${precmd_functions[@]}"; do __bp_status "$status"; "$f"; done
}
__bp_preexec() {
    [[ $__bp_armed == 1 ]] || return 0
    __bp_armed=0
    local line f
    line=$(HISTTIMEFORMAT= builtin history 1)
    [[ $line =~ ^[[:space:]]*[0-9]+[[:space:]]+(.*)$ ]] && line=${BASH_REMATCH[1]}
    for f in "${preexec_functions[@]}"; do "$f" "$line"; done
}
PROMPT_COMMAND='__bp_precmd; __bp_armed=1'
trap __bp_preexec DEBUG
"""


def check(ok, what):
    if not ok:
        raise AssertionError(what)


class World:
    """One temporary home with a fake hmm, a smcli-style twin of it, and the rc file of one shell."""

    def __init__(self, base, name, snippet):
        self.kind = VARIANTS[name][0]
        self.name = name
        self.dir = Path(tempfile.mkdtemp(dir=base)).resolve()
        (self.dir / "sub").mkdir()
        self.marks = self.dir / "marks"
        self.bins = {}
        for tool in ("hmm", "smcli"):
            log = self.dir / (tool + ".log")
            log.mkdir()
            path = self.dir / "fake bin" / "it's" / tool
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(FAKE.format(python=sys.executable, log=str(log)))
            path.chmod(0o755)
            self.bins[tool] = path
        self.snippet = self.dir / "hmm.sh"
        self.snippet.write_text(snippet(self.kind, str(self.bins["hmm"])))
        # The same hooks under the other prefix, as a second tool in the same shell would have.
        twin = snippet(self.kind, str(self.bins["smcli"]))
        (self.dir / "smcli.sh").write_text(twin.replace("_hmm", "_smcli").replace("HMM", "SMCLI"))

    def rc(self, twin, extra):
        marks, hmm = self.marks, self.snippet
        if self.kind == "fish":
            body = f"""function fish_prompt; echo -n '> '; end
function fish_greeting; end
function user_hook --on-event fish_postexec
    echo $status >> '{marks}'
end
alias hi 'echo hello'
function fish_should_add_to_history
    not string match -q 'secret*' -- $argv[1]
end
"""
        elif self.kind == "zsh":
            body = f"""PROMPT='> ' PROMPT2='. '
HISTSIZE=100 SAVEHIST=100
user_hook() {{ print -r -- $? >> '{marks}'; }}
precmd_functions=(user_hook)
alias hi='echo hello'
HISTORY_IGNORE='secret*'
"""
        else:
            body = f"""PS1='> ' PS2='. '
user_hook() {{ local s=$?; echo "$s" >> '{marks}'; return "$s"; }}
alias hi='echo hello'
HISTIGNORE='secret*'
"""
            body += BASH_PREEXEC if self.name == "bash5-preexec" else "PROMPT_COMMAND=user_hook\n"
        body += extra
        if twin:
            body += f"source '{self.dir / 'smcli.sh'}'\n"
        body += f"source '{hmm}'\nsource '{hmm}'\n"
        rc = self.dir / {"zsh": ".zshrc", "bash": "bashrc", "fish": "rc.fish"}[self.kind]
        rc.write_text(body)
        return rc

    def records(self, tool="hmm"):
        out = []
        for path in sorted((self.dir / (tool + ".log")).glob("*.json")):
            call = json.loads(path.read_text())
            argv = call["argv"]
            check(len(argv) == 8 and argv[0] == "record", f"argv {argv}")
            check(call["stdin"].endswith("\n") and "\n" in call["stdin"][:-1], f"stdin {call['stdin']!r}")
            alias, command = call["stdin"][:-1].split("\n", 1)
            keys = ("shell", "session", "directory", "exit", "pipe", "start", "end")
            out.append(dict(zip(keys, argv[1:]), alias=alias, command=command))
        return out


class Terminal:
    def __init__(self, world, shell, rc, env):
        args = {"zsh": ["-d", "-i"], "bash": ["--noprofile", "--rcfile", str(rc), "-i"],
                "fish": ["-i", "-C", f"source '{rc}'"]}[world.kind]
        base = {
            "PATH": "/usr/bin:/bin", "TERM": "xterm", "LANG": "en_US.UTF-8", "HOME": str(world.dir),
            "ZDOTDIR": str(world.dir), "HISTFILE": str(world.dir / "history"), "TMPDIR": str(world.dir),
            "XDG_CONFIG_HOME": str(world.dir / "config"), "XDG_DATA_HOME": str(world.dir / "data"),
            "XDG_STATE_HOME": str(world.dir / "state"), "XDG_CACHE_HOME": str(world.dir / "cache"),
        }
        base.update(env)
        self.world = world
        self.output = b""
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            os.chdir(world.dir)
            os.execve(shell, [shell] + args, base)
        self.exited = False

    def pump(self, timeout=0.01):
        if not select.select([self.fd], [], [], timeout)[0]:
            return
        try:
            data = os.read(self.fd, 65536)
        except OSError:
            data = b""
        if not data:
            time.sleep(timeout)
        self.output += data
        # Fish asks the terminal what it is and waits for the answer.
        for query, reply in ((rb"\x1b\[0?c", b"\x1b[?62;22c"), (rb"\x1b\[6n", b"\x1b[1;1R")):
            for _ in re.findall(query, data):
                os.write(self.fd, reply)

    def wait(self, done, what, timeout=10):
        deadline = time.monotonic() + timeout
        while not done():
            check(time.monotonic() < deadline, f"timed out: {what}\n{self.output[-1500:]!r}")
            self.pump()

    def marks(self):
        return self.world.marks.read_text().split() if self.world.marks.exists() else []

    def start(self):
        if self.world.kind == "fish":
            self.wait(lambda: b"> " in self.output, "first prompt")
        else:
            self.wait(lambda: self.marks(), "first prompt")

    def send(self, line):
        before = len(self.marks())
        os.write(self.fd, line.replace("\n", "\r").encode() + b"\r")
        self.wait(lambda: len(self.marks()) > before, line)

    def exit(self, line="exit"):
        os.write(self.fd, line.encode() + b"\r")

        def gone():
            self.exited = os.waitpid(self.pid, os.WNOHANG)[0] != 0
            return self.exited

        self.wait(gone, line)

    def close(self):
        if not self.exited:
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        os.close(self.fd)


def session(world, shell, body, twin=False, extra="", env={"HMM_SYNC": "1", "SMCLI_SYNC": "1"}):
    term = Terminal(world, shell, world.rc(twin, extra), env)
    try:
        term.start()
        body(term)
    finally:
        term.close()


def capture(world, shell):
    """Everything a single hook installation has to report."""
    kind = world.kind

    def body(term):
        term.send("echo ok")
        term.send("false")
        term.send("echo $status > status" if kind == "fish" else "echo $? > status")
        check((world.dir / "status").read_text().strip() == "1", "$? after false")
        term.send("true | false | true")
        term.send('echo "one\ntwo"')
        term.send(" echo spaced")
        term.send("hi there")
        term.send("cd sub")
        term.send("sleep 1.1")
        term.send("echo secret" if kind == "fish" else "secret=1")
        term.send("secretive-nothing")
        if kind == "bash":
            term.send("HISTCONTROL=ignorespace")
            term.send(" echo hidden")
        if kind == "fish":
            term.send("set -g fish_private_mode 1")
            term.send("echo private")
            term.send("set -e fish_private_mode")
        term.exit()

    session(world, shell, body)
    records = world.records()
    by = {r["command"]: r for r in records}
    commands = [r["command"] for r in records]
    check(len(commands) == len(set(commands)), f"recorded twice: {commands}")

    def get(command):
        check(command in by, f"{command!r} missing from {commands}")
        return by[command]

    check(get("echo ok")["exit"] == "0" and get("echo ok")["shell"] == kind, "success")
    check(get("false")["exit"] == "1", "failure code")
    pipe = get("true | false | true")
    check((pipe["exit"], pipe["pipe"]) == ("0", "0 1 0"), f"pipeline {pipe}")
    get('echo "one\ntwo"')
    # Every shell passes the leading space on, because `hmm record` skips such a command.
    get(" echo spaced")
    check(get("hi there")["alias"] == "echo hello there", f"alias {get('hi there')}")
    check(get("echo ok")["alias"] == "", "no alias")
    check(get("cd sub")["directory"] == str(world.dir), "directory of cd")
    slept = get("sleep 1.1")
    check(slept["directory"] == str(world.dir / "sub"), f"directory {slept}")
    check(1.0 <= float(slept["end"]) - float(slept["start"]) < 5, f"duration {slept}")
    check(abs(float(slept["start"]) - time.time()) < 120, f"epoch {slept}")
    get("exit")
    check(len({r["session"] for r in records}) == 1, "one session")
    # The DEBUG trap sees lines bash kept out of history, and marks them with a space so they are skipped.
    check(not [c for c in commands if ("secretive" in c or "hidden" in c) and c[0] != " "], f"excluded: {commands}")
    if kind == "fish":
        check("echo secret" in commands, "only a leading 'secret' is excluded")
        check("echo private" not in commands, "private mode")
    marks = world.marks.read_text().split()
    check("1" in marks, f"user hook status {marks}")


def background(world, shell):
    """Without HMM_SYNC a slow record must not delay the prompt, and exit still records."""
    def body(term):
        started = time.monotonic()
        term.send("echo one")
        term.send("echo two")
        check(time.monotonic() - started < 2.5, "the prompt waited for hmm record")
        term.wait(lambda: len(world.records()) == 2, "background records")
        term.exit()
        # At exit the record is written before the shell ends.
        check(any(r["command"] == "exit" for r in world.records()), "exit not recorded before the shell ended")

    session(world, shell, body, env={"FAKE_DELAY": "3"})


def beside_smcli(world, shell):
    def body(term):
        term.send("echo both")
        term.send("false | true")
        term.send("false")
        term.exit()

    session(world, shell, body, twin=True)
    hmm, smcli = world.records(), world.records("smcli")
    if world.name == "bash3.2-debug":
        # One DEBUG trap only: the second tool stands back and says so.
        check(not hmm, f"hmm replaced another DEBUG trap: {hmm}")
    else:
        check([r["command"] for r in hmm] == ["echo both", "false | true", "false", "exit"], f"hmm {hmm}")
        check(hmm[1]["pipe"] == "1 0" and hmm[2]["exit"] == "1", f"hmm status {hmm}")
    check([r["command"] for r in smcli] == ["echo both", "false | true", "false", "exit"], f"smcli {smcli}")
    check(smcli[2]["exit"] == "1", f"smcli status {smcli}")


def debug_trap(world, shell):
    """An existing DEBUG trap stays, and hmm says it did not install."""
    def body(term):
        term.send("echo kept")
        term.exit()

    session(world, shell, body, extra=f"trap 'echo x >> \"{world.dir}/trapped\"' DEBUG\n")
    check((world.dir / "trapped").exists(), "user DEBUG trap stopped firing")
    check(not world.records(), "installed over a DEBUG trap")


def real_database(world, shell, snippets):
    """The unchanged snippet of the real binary: a typed command reaches its database."""
    world.snippet.write_text(Path(snippets, world.kind).read_text())
    database = world.dir / "hmm.db"
    env = {"HMM_SYNC": "1", "HMM_DB": str(database), "HMM_CONFIG": str(world.dir / "none.json")}

    def body(term):
        term.send("echo really")
        term.exit()

    session(world, shell, body, env=env)
    with contextlib.closing(sqlite3.connect(database)) as db:
        rows = db.execute("select c.command, c.directory, c.exit_code, s.shell from commands c "
                          "join sessions s on s.id = c.session").fetchall()
    check(("echo really", str(world.dir), 0, world.kind) in rows, f"database rows {rows}")


def run_variant(name, base, snippets):
    shell = next((p for p in VARIANTS[name][1] if os.access(p, os.X_OK)), None)
    if shell is None:
        print("SKIP (shell not installed)")
        return
    kind = VARIANTS[name][0]

    def snippet(_, binary):
        line = "set -g _hmm_bin " if kind == "fish" else "_hmm_bin="
        if kind == "fish":
            quoted = "'" + binary.replace("\\", "\\\\").replace("'", "\\'") + "'"
        else:
            quoted = "'" + binary.replace("'", "'\\''") + "'"
        text, count = re.subn(rf"(?m)^(\s*){line}.*$", lambda m: m[1] + line + quoted, Path(snippets, kind).read_text())
        check(count == 1, "binary line not found in the snippet")
        return text

    cases = [capture, background, beside_smcli] + ([debug_trap] if name == "bash3.2-debug" else [])
    for case in cases:
        try:
            case(World(base, name, snippet), shell)
        except AssertionError as error:
            raise SystemExit(f"{case.__name__}: {error}")
    if Path(snippets, "real").exists():
        try:
            real_database(World(base, name, snippet), shell, snippets)
        except AssertionError as error:
            raise SystemExit(f"real_database: {error}")
    print("ok")


def generate(binary, base):
    """Write one snippet per shell. The wrapper's snippets embed a path with a space and a quote, run as is."""
    out = Path(base, "snippets")
    out.mkdir()
    if binary is None:
        package = Path(base, "wrapper")
        package.mkdir()
        (package / "package.blood").write_text('Package {\n    name: "hmm"\n    version: "0.1.0"\n    entry: "hmm.main"\n}\n')
        shutil.copy(ROOT / "shell.blood", package)
        shutil.copy(ROOT / "config.blood", package)
        (package / "main.blood").write_text(WRAPPER)
        subprocess.run(["blood", "build"], cwd=package, check=True, capture_output=True, timeout=40)
        command = [str(package / "hmm")]
    else:
        command = [str(Path(binary).resolve())]
    for kind in ("zsh", "bash", "fish"):
        args = command + ([kind, "/a b/it's/hmm"] if binary is None else ["shell-init", kind])
        text = subprocess.check_output(args, text=True, timeout=10)
        if binary is None:
            quoted = r"'/a b/it\'s/hmm'" if kind == "fish" else r"'/a b/it'\''s/hmm'"
            check(quoted in text, f"{kind} quoting")
        (out / kind).write_text(text)
    if binary is not None:
        (out / "real").touch()
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", help="take the hooks from `BINARY shell-init SHELL`")
    parser.add_argument("--variant", choices=VARIANTS, help=argparse.SUPPRESS)
    parser.add_argument("--dirs", nargs=2, help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.variant:
        run_variant(options.variant, *options.dirs)
        return 0
    started = time.monotonic()
    failed = False
    with tempfile.TemporaryDirectory(prefix="hmm-hooks-") as base:
        snippets = generate(options.binary, base)
        runs = {
            name: subprocess.Popen([sys.executable, __file__, "--variant", name, "--dirs", base, str(snippets)],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
            for name in VARIANTS
        }
        for name, run in runs.items():
            try:
                output = run.communicate(timeout=max(1, started + 55 - time.monotonic()))[0]
            except subprocess.TimeoutExpired:
                os.killpg(run.pid, signal.SIGKILL)
                output = run.communicate()[0] + "timed out"
            failed |= run.returncode != 0
            print(f"{name}: {output.strip()}")
    print(f"{time.monotonic() - started:.1f}s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
