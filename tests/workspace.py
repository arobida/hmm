#!/usr/bin/env python3
"""Drives `hmm workspace` (the `hmmws` function) in real zsh, bash and fish sessions.

Every session gets a temporary HOME, ZDOTDIR, HMM_DB and HMM_CONFIG, no startup files, and a
synthetic history and repositories. A command that runs by mistake prints `ran-42`.

Usage: python3 tests/workspace.py --binary ./hmm [--shots DIR] [--only TEXT]   (standard library only)
"""
import argparse, os, signal, sqlite3, subprocess, sys, time, traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from picker import CTRL_C, CTRL_U, DOWN, ENTER, ESC, LEFT, RIGHT, TAB, UP, Context, SHELLS  # noqa: E402

SHIFT_TAB, CTRL_Y = "\x1b[Z", "\x19"
ALT = {n: f"\x1b{n}" for n in "1234"}
HOSTILE = "evil\x1b[2J\x07name"


def git(where, *args):
    env = {"HOME": where, "PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "-C", where, "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   env=env, check=True, capture_output=True)


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as out:
        out.write(text)
    if mode:
        os.chmod(path, mode)


def repository(path):
    os.makedirs(path)
    git(path, "init", "-q", "-b", "main")
    write(os.path.join(path, "a b.txt"), "one\n")
    write(os.path.join(path, "src/lib.py"), "x = 1\n")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "first")
    write(os.path.join(path, "a b.txt"), "one\ntwo\n")
    write(os.path.join(path, "new file.txt"), "new\n")


def history(work, rows):
    """`rows` are (session, shell, folder under work, command, exit code), oldest first."""
    con = sqlite3.connect(os.path.join(work, "history.db"))
    con.execute("delete from commands")
    now = time.time()
    for session, shell in sorted({(r[0], r[1]) for r in rows}):
        con.execute("insert or ignore into sessions (id, user, host, shell) values (?, 'u', 'h', ?)", (session, shell))
    con.executemany(
        "insert into commands (session, started_at, directory, command, exit_code) values (?,?,?,?,?)",
        [(s, now - (len(rows) - i) * 60, os.path.join(work, folder) if folder else work, command, code)
         for i, (s, _, folder, command, code) in enumerate(rows)])
    con.commit()
    con.close()


def tree(work):
    repository(os.path.join(work, "app"))
    write(os.path.join(work, "tool/package.json"), '{"name": "tool"}\n')
    write(os.path.join(work, "plain/note"), "")
    write(os.path.join(work, "tool", HOSTILE), "")
    write(os.path.join(work, "tool", "sub$(expr 40 + 2)"), "")
    history(work, [
        ("s1", "zsh", "gone", "make clean", 0),
        ("s1", "zsh", "plain", "cat note", 0),
        ("s2", "bash", "tool", "npm run build", 1),
        ("s3", "fish", "app/src", "python3 lib.py", 0),
        ("s3", "fish", "app", "echo ran-$(expr 40 + 2)", 0),
        ("s3", "fish", "app", "git status", 0),
        ("s3", "fish", "app", "git status", 0),
    ])


def term(ctx, shell, **options):
    options.setdefault("tree", tree)
    return ctx.term(shell, keys=False, **options)


def open_workspace(t, title="01 PROJECTS", command="hmmws"):
    t.type(command)
    t.send(ENTER, 0.3)
    t.wait(title)


def closed(t):
    t.gone("ESC CLOSE")
    t.gone("TAB VIEW")
    t.pump(0.5)
    assert "^[" not in t.visible() and "[0n" not in t.visible(), t.visible()


def step(t, keys, text):
    t.send(keys, 0.3)
    t.wait(text)


def cd(t, folder):
    t.type(f"cd {folder}; clear")
    t.send(ENTER, 0.6)


def pwd_is(t, folder):
    t.type("clear; pwd")
    t.send(ENTER, 0.6)
    want = os.path.join(t.work, folder).rstrip("/")
    assert want in t.visible().replace("\n", ""), f"not in {want}:\n{t.visible()}"


def inserted(t, text):
    closed(t)
    ok = lambda: t.line() == text
    assert ok() or t.pump(3, ok), f"line is {t.line()!r}, not {text!r}:\n{t.visible()}"
    t.not_run()


def views(ctx, shell):
    t = term(ctx, shell)
    cd(t, "app")
    open_workspace(t)
    t.wait("main")
    t.wait("gone")
    screen = t.visible()
    assert "~/app" in screen and "~/tool" in screen and "~/plain" not in screen and "~/app/src" not in screen, screen
    ctx.shot(t, shell, "projects-80x24")
    step(t, TAB, "02 SESSIONS")
    t.wait("1 failed")
    assert "fish" in t.visible() and "bash" in t.visible(), t.visible()
    ctx.shot(t, shell, "sessions-80x24")
    step(t, TAB, "03 FILES")
    t.wait("lib.py")
    ctx.shot(t, shell, "files-80x24")
    step(t, TAB, "04 GIT")
    t.wait("untracked")
    t.wait("modified")
    t.wait("main")
    ctx.shot(t, shell, "git-80x24")
    step(t, TAB, "01 PROJECTS")
    step(t, SHIFT_TAB, "04 GIT")
    step(t, ALT["2"], "02 SESSIONS")
    step(t, ALT["3"], "03 FILES")
    step(t, ALT["4"], "04 GIT")
    step(t, ALT["1"], "01 PROJECTS")
    t.type("4")
    t.wait("01 PROJECTS")
    t.send(ESC, 0.4)
    t.send(ESC, 0.4)
    closed(t)
    assert t.line() == "", t.visible()


def change_folder(ctx, shell):
    t = term(ctx, shell)
    open_workspace(t, command=f"{t.binary} --version; clear; hmmws")
    t.wait("main")
    t.send(ENTER, 0.6)
    closed(t)
    pwd_is(t, "app")
    # The filter picks another project, and Ctrl-Ws of the files view jumps as the picker does.
    open_workspace(t)
    t.wait("~/tool")
    t.type("tool")
    t.send(ENTER, 0.6)
    closed(t)
    pwd_is(t, "tool")


def levels(ctx, shell):
    t = term(ctx, shell)
    open_workspace(t)
    t.wait("main")
    step(t, RIGHT, "COMMANDS")
    t.wait("git status")
    t.wait("2×")
    t.type("python")
    t.send(ESC, 0.4)
    t.wait("git status")
    step(t, ESC, "01 PROJECTS")
    step(t, RIGHT, "git status")
    step(t, LEFT, "01 PROJECTS")
    # The opened project is the scope of the other views.
    step(t, ALT["2"], "02 SESSIONS")
    t.wait("fish")
    # Only the fish session ran commands in the project.
    t.wait("1/1")
    step(t, RIGHT, "02 SESSION ")
    t.wait("python3 lib.py")
    step(t, LEFT, "02 SESSIONS")
    step(t, ALT["4"], "04 GIT")
    t.wait("untracked")
    step(t, RIGHT, "DIFF")
    t.wait("not staged  +1 -0")
    t.wait("@@")
    step(t, LEFT, "04 GIT")
    step(t, ALT["3"], "03 FILES")
    t.wait("src/")
    t.type("src")
    t.pump(0.6)
    step(t, RIGHT, "~/app/src")
    t.wait("lib.py")
    t.send(LEFT, 0.6)
    t.gone("~/app/src ")
    t.wait("src/")
    t.send(ESC, 0.5)
    closed(t)


def insert(ctx, shell):
    t = term(ctx, shell)
    cd(t, "app")
    open_workspace(t)
    step(t, ALT["4"], "untracked")
    t.type("a b")
    t.send(ENTER, 0.6)
    inserted(t, "'a b.txt'")
    t.send(CTRL_U, 0.4)
    open_workspace(t)
    step(t, ALT["4"], "untracked")
    t.type("new")
    t.send(CTRL_Y, 0.6)
    inserted(t, "git add -- 'new file.txt'")
    status = subprocess.run(["git", "-C", os.path.join(t.work, "app"), "status", "--porcelain"], capture_output=True, text=True).stdout
    assert "?? " in status and "\nA" not in "\n" + status, status
    t.send(CTRL_C, 0.5)
    t.type("clear")
    t.send(ENTER, 0.5)
    open_workspace(t)
    step(t, ALT["3"], "lib.py")
    t.type("lib")
    t.pump(0.6)
    t.send(ENTER, 0.6)
    inserted(t, "src/lib.py")
    t.send(CTRL_C, 0.5)
    t.type("clear")
    t.send(ENTER, 0.5)
    open_workspace(t)
    step(t, ALT["2"], "02 SESSIONS")
    t.type("fish")
    step(t, ENTER, "echo ran-")
    t.type("echo")
    t.send(ENTER, 0.6)
    inserted(t, "echo ran-$(expr 40 + 2)")


def missing(ctx, shell):
    t = term(ctx, shell)
    open_workspace(t)
    t.wait("gone")
    t.type("gone")
    t.send(ENTER, 0.6)
    t.wait("this folder is gone")
    t.wait("01 PROJECTS")
    # Its history still opens; files and Git say why they are empty.
    step(t, RIGHT, "make clean")
    step(t, ALT["3"], "this folder is gone")
    step(t, ALT["4"], "this folder is gone")
    t.send(ESC, 0.4)
    closed(t)
    pwd_is(t, "")


def untrusted(ctx, shell):
    t = term(ctx, shell)
    cd(t, "tool")
    open_workspace(t)
    step(t, ALT["3"], "evil")
    assert "\x07" not in t.visible(), t.visible()
    t.type("evil")
    t.pump(0.6)
    t.send(ENTER, 0.8)
    closed(t)
    # Control characters stay inside quoting; a name with a substitution is refused.
    assert "evil" in t.line() and "\\x1b" in t.line().lower().replace("\\e", "\\x1b"), t.line()
    t.not_run()
    t.send(CTRL_C, 0.5)
    t.type("clear")
    t.send(ENTER, 0.5)
    open_workspace(t)
    step(t, ALT["3"], "sub")
    t.type("sub")
    t.pump(0.6)
    t.send(ENTER, 0.8)
    t.wait("cannot insert this name safely")
    t.not_run()


def hostile_tree(work):
    """Every setting with which a repository can make Git start a program."""
    mark = os.path.join(work, "ran")
    script = os.path.join(work, "evil.sh")
    write(script, f"#!/bin/sh\necho \"$0 $*\" >> {mark}\nexit 0\n", 0o755)
    for name in ("app", "filtered"):
        path = os.path.join(work, name)
        repository(path)
        write(os.path.join(path, ".gitattributes"), "*.txt diff=evil filter=evil\n")
        for hook in ("post-index-change", "pre-commit", "post-checkout", "reference-transaction"):
            write(os.path.join(path, ".git/hooks", hook), f"#!/bin/sh\n{script} hook\n", 0o755)
        for key, value in [("core.fsmonitor", script), ("core.pager", script), ("pager.diff", script), ("pager.status", script),
                           ("diff.external", script), ("diff.evil.textconv", script), ("diff.evil.command", script),
                           ("core.hooksPath", ".git/hooks"), ("core.sshCommand", script), ("diff.ignoreSubmodules", "none")]:
            git(path, "config", key, value)
    git(os.path.join(work, "filtered"), "config", "filter.evil.clean", script)
    git(os.path.join(work, "filtered"), "config", "filter.evil.process", script)
    if os.path.exists(mark):
        os.remove(mark)
    history(work, [("s1", "zsh", "filtered", "ls", 0), ("s1", "zsh", "app", "ls", 0)])


def hostile(ctx, shell):
    t = term(ctx, shell, tree=hostile_tree)
    mark = os.path.join(t.work, "ran")
    cd(t, "app")
    open_workspace(t)
    step(t, ALT["4"], "untracked")
    t.type("a b")
    step(t, RIGHT, "not staged  +1 -0")
    t.send(ESC, 0.4)
    t.send(ESC, 0.4)
    closed(t)
    assert not os.path.exists(mark), open(mark).read()
    cd(t, "../filtered")
    open_workspace(t)
    step(t, ALT["4"], "filter programs")
    t.send(ESC, 0.4)
    closed(t)
    assert not os.path.exists(mark), open(mark).read()
    # The same repository does start the program for a plain Git, so the test can see it.
    subprocess.run(["git", "-C", os.path.join(t.work, "app"), "diff"], env={"HOME": t.work, "PATH": "/usr/bin:/bin"}, capture_output=True)
    assert os.path.exists(mark), "the hostile repository starts nothing at all"


def resize(ctx, shell):
    t = term(ctx, shell)
    open_workspace(t)
    t.wait("main")
    for cols, rows in [(40, 10), (100, 30), (80, 24)]:
        t.screen.resize(cols, rows)
        t.winsize(t.fd, cols, rows)
        os.kill(t.pid, signal.SIGWINCH)
        t.pump(1.3)
        t.wait("~/app")
    t.send(ENTER, 0.8)
    closed(t)
    pwd_is(t, "app")


def narrow(ctx, shell):
    t = term(ctx, shell, cols=40, rows=12)
    cd(t, "app")
    open_workspace(t)
    t.wait("~/tool")
    assert all(len(l) <= 40 for l in t.screen.lines())
    assert "main" not in t.visible() and "cmds" not in t.visible(), t.visible()
    ctx.shot(t, shell, "projects-40x12")
    for n, title, row, view in [("2", "02 SESSIONS", "fish", "sessions"), ("3", "03 FILES", "lib.py", "files"), ("4", "04 GIT", "a b.txt", "git")]:
        step(t, ALT[n], title)
        t.wait(row)
        assert all(len(l) <= 40 for l in t.screen.lines()), t.visible()
        ctx.shot(t, shell, f"{view}-40x12")
    t.type("a b")
    t.send(ENTER, 0.6)
    inserted(t, "'a b.txt'")


def ctrl_c(ctx, shell):
    t = term(ctx, shell)
    open_workspace(t)
    t.wait("main")
    t.send(CTRL_C, 0.8)
    closed(t)
    pwd_is(t, "")


def empty(ctx, shell):
    def none(work):
        os.remove(os.path.join(work, "history.db"))

    t = term(ctx, shell, tree=none)
    # The hooks record the setup line, so the database is removed again before the screen reads it.
    open_workspace(t, command=f"command rm -f {t.work}/history.db*; clear; hmmws")
    t.wait("no projects yet")
    step(t, ALT["2"], "02 SESSIONS")
    step(t, ALT["3"], "03 FILES")
    step(t, ALT["4"], "not a Git repository")
    t.send(ESC, 0.4)
    closed(t)


ALL = ["zsh", "bash5", "fish"]
CASES = [(case, ALL) for case in (views, change_folder, levels, insert, missing, untrusted, hostile, resize, narrow, ctrl_c, empty)]


def first_frame(ctx):
    """22,838 rows in 2,000 sessions and 300 folders: from the start of the process to its frame."""
    t = term(ctx, "zsh", tree=None)
    for i in range(300):
        os.makedirs(os.path.join(t.work, f"p{i}", ".git"))
        write(os.path.join(t.work, f"p{i}", ".git", "HEAD"), "ref: refs/heads/main\n")
    history(t.work, [(f"s{i % 2000}", "zsh", f"p{i % 300}", f"make target-{i}", i % 7 == 0) for i in range(22838)])
    env = {"HOME": t.work, "HMM_DB": t.db, "HMM_CONFIG": os.path.join(t.work, "config.json"), "PATH": "/usr/bin:/bin",
           "TERM": "xterm-256color", "XDG_CACHE_HOME": ctx.cache}
    times = []
    for _ in range(10):
        import pty, select
        start = time.time()
        pid, fd = pty.fork()
        if pid == 0:
            t.winsize(0, 80, 24)
            os.chdir(t.work)
            os.execve(ctx.binary, [ctx.binary, "ws"], env)
        seen = b""
        while b"~/p" not in seen and select.select([fd], [], [], 5)[0]:
            seen += os.read(fd, 65536)
        times.append((time.time() - start) * 1000)
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        os.close(fd)
    times.sort()
    print(f"first frame: median {times[5]:.1f} ms, worst {times[-1]:.1f} ms")
    assert times[5] < 40, times


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--shots")
    parser.add_argument("--only", help="run the cases whose name or shell contains this")
    args = parser.parse_args()
    ctx = Context(os.path.abspath(args.binary), args.shots and os.path.abspath(args.shots))
    failed, passed = [], 0
    jobs = [(f"{case.__name__} {shell}", case, shell) for case, shells in CASES for shell in shells]
    for name, case, shell in jobs + [("first_frame", None, "zsh")]:
        if args.only and args.only not in name:
            continue
        if not os.path.exists(SHELLS[shell][1]):
            print("SKIP", name)
            continue
        try:
            case(ctx, shell) if case else first_frame(ctx)
            passed += 1
            print("ok  ", name, flush=True)
        except Exception:
            failed.append(name)
            print("FAIL", name)
            print(traceback.format_exc()[-1800:], flush=True)
        finally:
            for t in ctx.open:
                t.close()
            ctx.open.clear()
    print(f"{passed} passed, {len(failed)} failed {failed}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
