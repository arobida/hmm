#!/usr/bin/env python3
"""Drives a demo of theme.blood + screen.blood through a pseudo-terminal under x=$(...).

The demo is built in a temporary package; it is not an hmm command.
Usage: python3 tests/screen.py [--shots DIR]   (standard library only)
"""
import shells as installed
import codecs, fcntl, os, pty, re, select, shutil, signal, struct, subprocess, sys, tempfile
import termios, time, unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PACKAGE = """Package {
    name: "hmm"
    entry: "hmm.main"
    ffi: Ffi { symbols: [] }
    deps: [Dep { name: "tui", source: .Blood, caps: [.Env], allow_ffi: true }, Dep { name: "terminal", source: .Blood, caps: [.Env], allow_ffi: true }, Dep { name: "ui.tokens", source: .Blood }]
}
"""

DEMO = r'''namespace hmm

struct Demo {
    query: str = ""
    cursor: u64 = 0
    items: Vec<str> = []
    busy: bool = false
    picked: str = ""
}

priv fn found(d: Demo) -> Vec<str> {
    let out: Vec<str> = []
    for item in d.items {
        if item.contains(d.query) { out.push(item.clone()) }
    }
    out
}

priv fn demo_view(d: Demo) -> Panel {
    let items: Vec<Item> = []
    for text in found(d) {
        let at = text.find(d.query) catch { NotFound {} => 0 }
        items.push(Item { text: text.clone(), detail: "2m ~/Dev/hmm", matches: [(at, at + d.query.len())], mark: if text.starts_with("false") { "x" } else { " " } })
    }
    Panel {
        title: "history", japanese: "履歴", tabs: ["history", "suggest", "tldr"], query: d.query.clone(),
        items: move items, cursor: d.cursor, total: d.items.len(), busy: d.busy,
        hints: [Hint { key: "↑↓", label: "move" }, Hint { key: "⏎", label: "insert" }, Hint { key: "ESC", label: "cancel" }],
    }
}

priv fn demo_key(mut d: Demo, move input: Input<str>) -> Flow {
    match input {
        .Data(text) => {
            d.items.push(text.clone())
            d.busy = false
        },
        .Term(event) => {
            if event is terminal.Event.Key { code, .. } {
                let rows = found(d)
                if code == terminal.KEY_ESCAPE { return .Cancel }
                if code == terminal.KEY_ENTER {
                    if d.cursor < rows.len() {
                        d.picked = rows[d.cursor].clone()
                        return .Done
                    }
                } else if code == terminal.KEY_UP {
                    if d.cursor > 0 { d.cursor -= 1 }
                } else if code == terminal.KEY_DOWN {
                    if d.cursor + 1 < rows.len() { d.cursor += 1 }
                } else if code == 33 {
                    // A trap, to show that the terminal comes back after one.
                    d.picked = rows[rows.len() + 1].clone()
                } else if code >= 32 && code < 127 {
                    let one: [u8; 1] = [code.to_u8(); 1]
                    d.query.push(std.text.from_utf8_slice(one) catch { std.Malformed { .. } => "" })
                    d.cursor = 0
                }
            }
        },
    }
    .Stay
}

pub fn main() -> u8 {
    provide { std.sys.Host, terminal.HostSys, terminal.TermWakeCtlSys, terminal.TermWakeSys, std.os.ExitCleanup, std.os.Libc, std.tasks.PoolTasks } {
        let d = Demo { busy: (std.sys.Env.var("DEMO_LATE") ?? "") == "1" }
        for item in ["git status", "cargo test", "false --flag", "echo 漢字 é", "ls -la", "rg TODO", "docker ps", "brew update", "blood check", "make clean", "vim notes.md", "ssh build", "git log --oneline"] {
            d.items.push(item.clone())
        }
        let late = d.busy
        let inbox = std.sync.Shared.new_mutex<Vec<str>>([])
        defer std.sync.Shared.release_mutex(move inbox)
        let wake = terminal.WakeChannel.open()
        defer terminal.WakeChannel.close(move wake)
        let waker = wake.waker()
        let end = scope {
            let task = fork {
                let news = inbox.share()
                defer std.sync.Shared.release_mutex(move news)
                if late {
                    std.tasks.sleep(std.time.millis(1500)) catch { std.tasks.Cancelled { .. } => {} }
                    std.sync.Shared.with_mutex(news) { mut n => n.push("late arrival") }
                    let _ = waker.wake()
                }
            }
            let end = run_screen(mut d, 12, { s => demo_view(s) }, { mut s, move i => demo_key(mut s, move i) }, inbox, wake)
            std.tasks.Task.join_ok(move task)
            end
        }
        match end {
            .Done => {
                std.sys.Stdio.write_out(d.picked) catch { std.sys.IoError { .. } => return 2 }
                0
            },
            .Cancelled => 1,
            .NoTerminal => 2,
        }
    }
}
'''


class Screen:
    """The few VT sequences that tui and the screen send, with scrollback."""

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.grid = [self.blank() for _ in range(rows)]
        self.back, self.x, self.y, self.saved, self.rest = [], 0, 0, (0, 0), ""
        self.decode = codecs.getincrementaldecoder("utf-8")("replace").decode

    def blank(self):
        return [" "] * self.cols

    def feed(self, data):
        s = self.rest + self.decode(data)
        self.rest, i = "", 0
        token = re.compile(r"\x1b\[([0-?]*)[ -/]*([@-~])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[P_^X][^\x1b]*\x1b\\|\x1b([78=>M])|\x1b\([A-Z0-9]")
        while i < len(s):
            c = s[i]
            if c == "\x1b":
                m = token.match(s, i)
                if not m:
                    if len(s) - i < 64:
                        self.rest = s[i:]
                        return
                    i += 1
                    continue
                if m[2]:
                    self.csi(m[1], m[2])
                elif m[3] == "7":
                    self.saved = (self.x, self.y)
                elif m[3] == "8":
                    self.x, self.y = self.saved
                i = m.end()
                continue
            if c == "\r":
                self.x = 0
            elif c == "\n":
                self.down()
            elif c == "\b":
                self.x = max(0, self.x - 1)
            elif c >= " ":
                self.put(c)
            i += 1

    def down(self):
        if self.y + 1 < self.rows:
            self.y += 1
        else:
            self.back.append(self.grid.pop(0))
            self.grid.append(self.blank())

    def put(self, c):
        if unicodedata.combining(c) or unicodedata.category(c) in ("Cf", "Me", "Mn"):
            if self.x:
                self.grid[self.y][self.x - 1] += c
            return
        w = 2 if unicodedata.east_asian_width(c) in "WF" else 1
        if self.x + w > self.cols:
            self.x = 0
            self.down()
        self.grid[self.y][self.x] = c
        if w == 2:
            self.grid[self.y][self.x + 1] = ""
        self.x += w

    def csi(self, args, final):
        if args[:1] in ("?", ">", "<", "="):
            assert "1049" not in args, "the alternate screen was used"
            return
        n = [int(a) if a.isdigit() else 0 for a in re.split("[;:]", args)] if args else [0]
        k = max(1, n[0])
        if final == "A":
            self.y = max(0, self.y - k)
        elif final == "B":
            self.y = min(self.rows - 1, self.y + k)
        elif final == "C":
            self.x = min(self.cols - 1, self.x + k)
        elif final == "D":
            self.x = max(0, self.x - k)
        elif final == "G":
            self.x = min(self.cols - 1, k - 1)
        elif final == "d":
            self.y = min(self.rows - 1, k - 1)
        elif final in "Hf":
            self.y = min(self.rows - 1, k - 1)
            self.x = min(self.cols - 1, max(1, n[1] if len(n) > 1 else 1) - 1)
        elif final == "J":
            if n[0] == 0:
                self.grid[self.y][self.x:] = [" "] * (self.cols - self.x)
                for r in range(self.y + 1, self.rows):
                    self.grid[r] = self.blank()
            elif n[0] == 2:
                self.grid = [self.blank() for _ in range(self.rows)]
        elif final == "K":
            lo, hi = (self.x, self.cols) if n[0] == 0 else (0, self.x + 1) if n[0] == 1 else (0, self.cols)
            self.grid[self.y][lo:hi] = [" "] * (hi - lo)
        elif final == "X":
            end = min(self.cols, self.x + k)
            self.grid[self.y][self.x:end] = [" "] * (end - self.x)
        elif final == "b":
            last = self.grid[self.y][self.x - 1]
            for _ in range(k):
                self.put(last)

    def resize(self, cols, rows):
        for r in self.grid:
            r[cols:] = []
            r += [" "] * (cols - len(r))
        self.cols = cols
        while len(self.grid) > rows:
            if self.y >= rows:
                self.back.append(self.grid.pop(0))
                self.y -= 1
            else:
                self.grid.pop()
        self.grid += [self.blank() for _ in range(rows - len(self.grid))]
        self.rows = rows
        self.x, self.y = min(self.x, cols - 1), min(self.y, rows - 1)

    def lines(self):
        return ["".join(r).rstrip() for r in self.grid]

    def text(self):
        return "\n".join(["".join(r).rstrip() for r in self.back] + self.lines())


class Term:
    def __init__(self, work, cols=80, rows=24, env=None, before=30):
        self.work, self.screen, self.raw = work, Screen(cols, rows), b""
        script = (
            f"for i in $(seq 1 {before}); do print earlier-$i; done; a=$(stty -g); "
            f"x=$({work}/demo); rc=$?; b=$(stty -g); "
            f'print -r -- "$a" >{work}/before; print -r -- "$b" >{work}/after; print -r -- "RC=$rc X=[$x] DONE"'
        )
        full = {"HOME": work, "PATH": "/usr/bin:/bin", "TERM": "xterm-256color", "COLORTERM": "truecolor", "LANG": "en_US.UTF-8", **(env or {})}
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            self.winsize(0, cols, rows)
            os.execve(installed.ZSH, ["zsh", "-f", "-c", script], full)

    def winsize(self, fd, cols, rows):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def pump(self, seconds, until=None):
        end = time.time() + seconds
        while time.time() < end:
            if until and until in self.screen.text():
                return True
            if select.select([self.fd], [], [], 0.05)[0]:
                try:
                    data = os.read(self.fd, 65536)
                except OSError:
                    break
                if not data:
                    break
                self.raw += data
                self.screen.feed(data)
        return bool(until) and until in self.screen.text()

    def wait(self, text, seconds=8):
        assert self.pump(seconds, text), f"no {text!r} in:\n{self.screen.text()}\n{self.raw[-600:]!r}"

    def send(self, keys, pause=0.3):
        os.write(self.fd, keys)
        self.pump(pause)

    def demo_pid(self):
        out = subprocess.run(["pgrep", "-f", f"^{self.work}/demo$"], capture_output=True, text=True).stdout.split()
        return int(out[0]) if out else None

    def finish(self):
        self.wait("DONE")
        self.pump(0.3)
        os.waitpid(self.pid, 0)
        os.close(self.fd)
        same = settings(os.path.join(self.work, "before")) == settings(os.path.join(self.work, "after"))
        return self.screen.text().replace("DONE", f"SAME={'yes' if same else 'no'}")


def settings(path):
    # PENDIN is kernel state (input waiting to be read again), not a setting; macOS sets it on
    # the way back to canonical mode.
    text = open(path).read().strip()
    return re.sub(r"lflag=([0-9a-f]+)", lambda m: f"lflag={int(m[1], 16) & ~0x20000000:x}", text)


def check_end(term, rc, value="", name=""):
    text = term.finish()
    lines = [l for l in text.split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    assert f"RC={rc} X=[{value}] SAME=yes" in lines[-1], f"{name}:\n{text}"
    # Nothing of the frame is left, and the scrollback is whole: the status follows the last line.
    assert "HISTORY" not in text and "履" not in text, f"{name}: rows left\n{text}"
    before = [l for l in lines[:-1] if l]
    expected = [f"earlier-{i}" for i in range(1, 31)]
    kept = [l for l in before if l.startswith("earlier-")]
    assert kept == expected, f"{name}: scrollback changed\n{text}"
    gap = len(lines) - 2 - lines.index("earlier-30")
    print(f"ok {name}: rc={rc} blank lines before the next output={gap}")


def build(work):
    src = os.path.join(work, "pkg")
    os.makedirs(src)
    for name in ("theme.blood", "theme_color.blood", "theme_path.blood", "screen.blood"):
        shutil.copy(os.path.join(ROOT, name), src)
    open(os.path.join(src, "package.blood"), "w").write(PACKAGE)
    open(os.path.join(src, "main.blood"), "w").write(DEMO)
    for cmd in (["blood", "pkg", "lock"], ["blood", "build", "-o", os.path.join(work, "demo")]):
        done = subprocess.run(cmd, cwd=src, capture_output=True, text=True)
        if done.returncode:
            sys.exit(done.stdout + done.stderr)


def main():
    shots = sys.argv[sys.argv.index("--shots") + 1] if "--shots" in sys.argv else None
    work = os.path.realpath(tempfile.mkdtemp(prefix="hmm-screen-"))
    failed = []
    try:
        build(work)

        def case(name, run):
            try:
                run(name)
            except AssertionError as e:
                failed.append(name)
                print(f"FAIL {name}: {e}")

        def keys(send, rc, value="", **options):
            def run(name):
                t = Term(work, **options)
                t.wait("git status")
                for k in send:
                    t.send(k)
                check_end(t, rc, value, name)
            return run

        case("enter", keys([b"\x1b[B", b"\r"], 0, "cargo test"))
        case("filter then enter", keys([b"r", b"e", b"w", b"\r"], 0, "brew update"))
        case("esc", keys([b"\x1b"], 1))
        case("ctrl-c", keys([b"\x03"], 1))
        case("trap", lambda name: trap(work, name))

        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            def run(name, sig=sig):
                t = Term(work)
                t.wait("git status")
                os.kill(t.demo_pid(), sig)
                check_end(t, 128 + sig, "", name)
            case(sig.name, run)

        def six_rows(name):
            t = Term(work, 40, 6)
            t.wait("git status")
            lines = t.screen.lines()
            assert lines[1].startswith(" 01 HISTORY") and "ESC" in "\n".join(lines), "\n".join(lines)
            for _ in range(5):
                t.send(b"\x1b[B", 0.1)
            assert "▶  rg TODO" in "\n".join(t.screen.lines()), t.screen.text()
            t.send(b"\r")
            check_end(t, 0, "rg TODO", name)
        case("6 rows", six_rows)

        def resize(name):
            t = Term(work)
            t.wait("git status")
            for cols, rows in ((40, 12), (30, 8), (80, 24)):
                t.screen.resize(cols, rows)
                t.winsize(t.fd, cols, rows)
                t.pump(1.6)
                shown = "\n".join(t.screen.lines())
                assert shown.count("01 HISTORY") == 1 and shown.count("> ▏") == 1, f"{cols}x{rows}:\n{shown}"
            t.send(b"\x1b")
            text = t.finish()
            assert "RC=1 X=[] SAME=yes" in text, text
            left = text.count("01 HISTORY")
            assert not left and "▶" not in text, f"rows left after resize:\n{text}"
            print(f"ok {name}")
        case("resize", resize)

        def late(name):
            t = Term(work, env={"DEMO_LATE": "1"})
            t.wait("LOADING")
            assert "late arrival" not in t.screen.text()
            t.wait("14/14")
            assert "LOADING" not in "\n".join(t.screen.lines())
            t.send(b"late")
            t.send(b"\r")
            check_end(t, 0, "late arrival", name)
        case("late data", late)

        def no_color(name):
            t = Term(work, env={"NO_COLOR": "1"})
            t.wait("git status")
            assert not re.search(rb"\x1b\[[0-9;:]*(?<![0-9])([34]8[;:][25]|[349][0-7]|10[0-7])[;:m]", t.raw), repr(t.raw)
            assert re.search(rb"\x1b\[[0-9;]*(?<![0-9])7[;m]", t.raw), "the cursor row is not reversed"
            t.send(b"\x1b")
            check_end(t, 1, "", name)
        case("NO_COLOR", no_color)

        def closed(name):
            t = Term(work)
            t.wait("git status")
            pid = t.demo_pid()
            assert pid
            os.close(t.fd)
            for _ in range(60):
                if not t.demo_pid():
                    break
                time.sleep(0.1)
            alive = t.demo_pid()
            if alive:
                os.kill(alive, signal.SIGKILL)
            os.waitpid(t.pid, 0)
            assert not alive, "the demo outlived its terminal"
            print(f"ok {name}: the process ends")
        case("closed terminal", closed)

        if shots:
            os.makedirs(shots, exist_ok=True)
            for cols, rows in ((80, 24), (40, 12)):
                t = Term(work, cols, rows, before=3)
                t.wait("git status")
                t.send(b"\x1b[B")
                path = os.path.join(shots, f"screen-{cols}x{rows}.txt")
                open(path, "w").write("\n".join(t.screen.lines()) + "\n")
                t.send(b"\x1b")
                t.finish()
                print("shot", path)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    sys.exit(f"failed: {', '.join(failed)}" if failed else 0)


def trap(work, name):
    t = Term(work)
    t.wait("git status")
    t.send(b"!", 1)
    text = t.finish()
    last = [l for l in text.split("\n") if l][-1]
    assert "SAME=yes" in last and "RC=0" not in last and "HISTORY" not in text, text
    print(f"ok {name}: {last}")


if __name__ == "__main__":
    main()
