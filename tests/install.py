#!/usr/bin/env python3
"""End to end test of scripts/install.sh and scripts/uninstall.sh: python3 tests/install.py

Every run gets a temporary HOME and prefix. The only real folder used is Blood's cache, for the offline build.
"""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def main():
    blood = shutil.which("blood")
    assert blood, "blood is not on PATH"
    with tempfile.TemporaryDirectory() as temp:
        home = Path(temp).resolve()
        prefix = home / "my prefix"
        system = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
        build = system | {
            "PATH": f"{Path(blood).parent}:/usr/bin:/bin",
            "XDG_CACHE_HOME": os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache")),
        }

        def run(argv, env=system, code=0, stdin=""):
            done = subprocess.run([str(a) for a in argv], input=stdin, capture_output=True, text=True, env=env, cwd=home, timeout=600)
            assert done.returncode == code, f"{argv}: exit {done.returncode}, not {code}\n{done.stdout}{done.stderr}"
            return done.stdout + done.stderr

        install = [REPO / "scripts/install.sh", "--prefix", prefix]
        hmm = prefix / "bin/hmm"
        share = prefix / "share/hmm"
        uninstall = [share / "uninstall.sh", "--prefix", prefix]

        # A file that the script did not install is not replaced.
        hmm.parent.mkdir(parents=True)
        hmm.write_text("other")
        run(install, build, code=1)
        assert hmm.read_text() == "other"
        hmm.unlink()

        out = run(install, build)
        assert "ok    dense model: " in out and f"'{hmm}' shell-init zsh" in out, out
        for name in ["blink-shell/model.safetensors", "tldr/tldr.jsonl", "cheat/cheat.jsonl", "THIRD_PARTY_NOTICES.md", "blood/LICENSE"]:
            assert (share / name).is_file(), name

        for command in ["git push origin main", "tar -czf backup.tgz photos"]:
            run([hmm, "record", "zsh", "s1", "/tmp", "0", "0", "1700000000.000", "1700000000.000"], stdin=f"\n{command}\n")
        # No word of the query is in the command, so only the installed model can rank it first.
        found = json.loads(run([hmm, "search", "compress", "a", "folder", "into", "an", "archive", "--json"]))
        assert found and "tar -czf" in json.dumps(found[0]), found

        # Again over it, with a file that an older version had and one that the user added.
        stale, mine = share / "old-data", share / "mine"
        stale.write_text("old")
        mine.write_text("mine")
        with (share / "installed-files").open("a") as manifest:
            manifest.write("share/hmm/old-data\n")
        inode = hmm.stat().st_ino
        run(install, build)
        assert not stale.exists() and mine.exists() and hmm.stat().st_ino != inode
        assert not list(prefix.rglob("*.new.*"))

        config, state = home / ".config/hmm", home / ".local/state/hmm"
        config.mkdir(parents=True, exist_ok=True)
        (config / "config.json").write_text("{}")
        neighbour = prefix / "bin/neighbour"
        neighbour.write_text("keep")
        out = run(uninstall)
        assert "shell-init" in out and "hmm workflow list" in out, out
        assert not hmm.exists() and sorted(p.name for p in share.iterdir()) == ["mine"]
        assert neighbour.exists() and (state / "history.db").exists() and (config / "config.json").exists()

        mine.unlink()
        share.rmdir()
        run(install, build)
        out = run([*uninstall, "--purge"], stdin="n\n")
        assert str(state) in out and str(config) in out and state.exists() and config.exists() and not share.exists(), out
        # The copy in the checkout can purge after the program is gone.
        run([REPO / "scripts/uninstall.sh", "--prefix", prefix, "--purge"], stdin="y\n")
        assert not state.exists() and not config.exists() and neighbour.exists()
    print("install: passed")


if __name__ == "__main__":
    main()
