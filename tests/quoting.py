#!/usr/bin/env python3
"""Proves that quote_word (parse.blood) is read back byte for byte by the real shells.

Each shell runs the quoted word as a script and as typed interactive input, with a temporary
HOME without startup files. Harmless `touch` markers show whether a name ran as code.
Usage: python3 tests/quoting.py   (standard library only)
"""
import shells as installed
import os, re, shutil, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MAIN = """namespace hmm

pub fn main() -> u8 {
    provide { std.sys.Host } {
        let args = std.os.args()
        if args.len() > 2 {
            std.sys.Stdio.write_out(if insertable(args[1], args[0]) { "yes" } else { "no" }) catch { std.sys.IoError { .. } => return 2 }
            return 0
        }
        std.sys.Stdio.write_out(quote_word(args[1].clone(), args[0].clone())) catch { std.sys.IoError { .. } => return 2 }
        0
    }
}
"""

NAMES = [
    "", "plain.txt", "a b", "  lead and trail  ", "a'b", 'a"b', "'", "it's \\ here\\", "a\\'b",
    "a\nb", "a\n", "\nb", "a\tb", "a\rb", "\x01a\x1bb\x7f", "a'\n'b", "a\\\nb", "\x1b[31m",
    "$(touch M1)", "a$(touch M2)\n", "`touch M3`", "a'`touch M4`'", "\";touch M5;\"", "';touch M6;'",
    "a;touch M7", "a|touch M8", "a&touch M9", "(touch M10)", "$HOME", "${HOME}", "{a,b}", "*", "?x",
    "[ab]", "#c", "%1", "=ls", "^x^y", "<x>", "!", "!!", "a!b", "!touch", "a!\nb", "~", "~/x",
    "~root", "-", "-rf", "--help", "-a b", "漢字 é", "e\u0301", "a\u00a0b", "a\u202eb",
    "a\u0085b", "é\n$(touch M11)", "😀",
]


# (typed before the cursor, typed after it, whether insertion is allowed)
CONTEXTS = [
    ("printf %s ", "", True),
    ("x=$(printf %s ", ")", True),
    ('echo "$(printf %s ', ')"', True),
    ("(printf %s ", ")", True),
    ("true && echo [ab] ", "", True),
    ('echo "', '"', False),
    ("echo `echo ", "`", False),
    ("cat <<E\n", "\nE", False),
    ("echo $((1 + ", "))", False),
]


def shells():
    found = []
    for label, path, flags in (
        ("zsh", installed.ZSH, ["-f"]),
        ("bash 3", installed.BASH3, ["--norc", "--noprofile"]),
        ("bash", installed.BASH5, ["--norc", "--noprofile"]),
        ("fish", installed.FISH, ["--no-config"]),
    ):
        if not path and label == "bash 3":  # Only macOS still ships it.
            print("SKIP bash 3")
            continue
        label = label.split()[0]
        if not path:
            sys.exit(f"missing shell: {label}")
        version = subprocess.run([path, "--version"], capture_output=True, text=True).stdout.split("\n")[0]
        found.append((label, path, flags, version))
    return found


def main():
    work = os.path.realpath(tempfile.mkdtemp(prefix="hmm-quoting-"))
    try:
        src, home = os.path.join(work, "pkg"), os.path.join(work, "home")
        os.makedirs(src)
        os.makedirs(home)
        for name in ("parse.blood", "insert.blood"):
            shutil.copy(os.path.join(ROOT, name), src)
        # parse.blood uses the byte classes of record.blood, which needs much more to compile.
        record = open(os.path.join(ROOT, "record.blood")).read()
        classes = re.findall(r"^priv fn (?:is_|all_name)\w+\(.*?^}\n", record, re.M | re.S)
        open(os.path.join(src, "classes.blood"), "w").write("namespace hmm\n\n" + "".join(classes))
        open(os.path.join(src, "package.blood"), "w").write('Package { name: "hmm"\n    entry: "hmm.main" }\n')
        open(os.path.join(src, "main.blood"), "w").write(MAIN)
        tool = os.path.join(work, "quote")
        built = subprocess.run(["blood", "build", "-o", tool], cwd=src, capture_output=True, text=True)
        if built.returncode:
            sys.exit(built.stdout + built.stderr)
        failed = 0
        for label, shell, flags, version in shells():
            bad = []
            if label != "fish":
                # The interactive runs mean something only if `!` expands there.
                seen = subprocess.run([shell, *flags, "-i"], input=b"printf x\nprintf '<%s>' \"!!\"\n", cwd=work,
                                      env={"HOME": home, "HISTFILE": "/dev/null"}, capture_output=True,
                                      timeout=10, start_new_session=True).stdout
                if b"<printf x>" not in seen:
                    bad.append(f"  history expansion is off in interactive mode: {seen!r}")
            for name in NAMES:
                word = subprocess.run([tool, label, name], capture_output=True, check=True).stdout
                want = ("./" + name if name.startswith("-") else name).encode() + b"\0"
                line = b"printf '%s\\0' " + word + b" >out\n"
                for mode in ("script", "interactive"):
                    for locale in ("en_US.UTF-8", "C"):
                        # bash 3.2's readline in the C locale drops 8-bit bytes from typed input,
                        # quoted or not. That is its input setting, not the quoting.
                        if mode == "interactive" and locale == "C" and "version 3.2" in version and not name.isascii():
                            continue
                        cwd = tempfile.mkdtemp(dir=work)
                        env = {"HOME": home, "PATH": "/usr/bin:/bin", "LANG": locale, "TERM": "dumb", "HISTFILE": "/dev/null"}
                        if mode == "script":
                            open(os.path.join(cwd, "s"), "wb").write(line)
                            subprocess.run([shell, *flags, "s"], cwd=cwd, env=env, capture_output=True, timeout=10)
                        else:
                            subprocess.run([shell, *flags, "-i"], input=line, cwd=cwd, env=env, capture_output=True,
                                           timeout=10, start_new_session=True)
                        try:
                            got = open(os.path.join(cwd, "out"), "rb").read()
                        except OSError:
                            got = None
                        extra = sorted(set(os.listdir(cwd)) - {"s", "out"})
                        if got != want or extra:
                            bad.append(f"  {name!r} {mode} {locale}: {word!r} read as {got!r} {extra}")
                        shutil.rmtree(cwd)
            # insertable: where it says yes, a hostile name stays data; where it says no, one may run.
            hostile = subprocess.run([tool, label, "$(touch MARK)"], capture_output=True, check=True).stdout
            ran = []
            for before, after, allowed in CONTEXTS:
                if label == "fish" and ("<<" in before or "$((" in before or "`" in before):
                    continue
                says = subprocess.run([tool, label, before, "?"], capture_output=True, check=True).stdout == b"yes"
                cwd = tempfile.mkdtemp(dir=work)
                open(os.path.join(cwd, "s"), "wb").write(before.encode() + hostile + after.encode() + b"\n")
                subprocess.run([shell, *flags, "s"], cwd=cwd, env={"HOME": home, "PATH": "/usr/bin:/bin"}, capture_output=True, timeout=10)
                marked = os.path.exists(os.path.join(cwd, "MARK"))
                if says != allowed or (says and marked):
                    bad.append(f"  insertable({before!r}) = {says}, ran code: {marked}")
                if marked:
                    ran.append(before)
                shutil.rmtree(cwd)
            if not ran:
                bad.append("  no refused context ran code, so the check proves nothing")
            failed += len(bad)
            print(f"{'FAIL' if bad else 'ok'} {version}: {len(NAMES)} names")
            print("\n".join(bad[:8]))
        sys.exit(1 if failed else 0)
    finally:
        shutil.rmtree(work, ignore_errors=True)


main()
