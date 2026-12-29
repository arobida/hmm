"""The shells that the tests drive, found by name and version on macOS and Linux. "" means not installed."""
import shutil
import subprocess

PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"


def _bash(old):
    for folder in PATH.split(":"):
        path = shutil.which("bash", path=folder)
        if path and (_major(path) < 4) == old:
            return path
    return ""


def _major(path):
    out = subprocess.run([path, "--norc", "--noprofile", "-c", "echo $BASH_VERSINFO"], capture_output=True, text=True)
    return int(out.stdout)


ZSH = shutil.which("zsh", path="/bin:" + PATH) or ""
BASH3 = _bash(True)
BASH5 = _bash(False)
FISH = shutil.which("fish", path=PATH) or ""
RG = shutil.which("rg", path=PATH) or ""
