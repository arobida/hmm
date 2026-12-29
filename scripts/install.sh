#!/bin/bash
# Builds hmm and installs it. No network, no sudo, and no change to shell startup files.
# Safe to run again: each file is replaced by a rename, so running shells are not disturbed.
#
# Usage: scripts/install.sh [--prefix DIR]   (default ~/.local)
set -euo pipefail

die() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }

prefix="$HOME/.local"
while (($#)); do
    case $1 in
        --prefix) prefix=${2:?--prefix needs a directory}; shift 2 ;;
        -h | --help) sed -n '2,5p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) printf 'install.sh: unknown option %s (see --help)\n' "$1" >&2; exit 2 ;;
    esac
done
[[ $prefix == /* ]] || prefix="$PWD/$prefix"

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
share="$prefix/share/hmm"
manifest="$share/installed-files"
if [[ ! -f $manifest ]]; then
    for path in "$prefix/bin/hmm" "$share"; do
        [[ ! -e $path && ! -L $path ]] || die "$path exists and this script did not install it. Move it first."
    done
fi

command -v blood > /dev/null || die "blood is not on PATH"
for file in data/tldr/tldr.jsonl data/cheat/cheat.jsonl models/blink-shell/model.safetensors models/blink-shell/tokenizer.json models/blink-shell/config.json THIRD_PARTY_NOTICES.md; do
    [[ -s $repo/$file ]] || die "missing or empty $file"
done

stage="$(mktemp -d "${TMPDIR:-/tmp}/hmm-install.XXXXXX")"
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/bin" "$stage/share/hmm/blood"
printf '==> Building\n'
(cd "$repo" && blood build --release --offline -o "$stage/bin/hmm") || die "the build failed"
"$stage/bin/hmm" --version > /dev/null || die "the built hmm does not run"

cp -R "$repo/data/tldr" "$repo/data/cheat" "$repo/models/blink-shell" "$stage/share/hmm/"
cp "$repo/THIRD_PARTY_NOTICES.md" "$repo/scripts/uninstall.sh" "$stage/share/hmm/"
# Blood's own notices come from the toolchain that built the binary.
blood_bin="$(command -v blood)"
while [[ -L $blood_bin ]]; do
    link="$(readlink "$blood_bin")"
    [[ $link == /* ]] || link="$(dirname "$blood_bin")/$link"
    blood_bin=$link
done
blood_home="$(cd -P "$(dirname "$blood_bin")" && pwd)"
for file in LICENSE THIRD-PARTY-NOTICES.md UNICODE-LICENSE.txt; do
    if [[ -f $blood_home/$file ]]; then
        cp "$blood_home/$file" "$stage/share/hmm/blood/"
    else
        printf 'install.sh: warning: %s is not in %s; Blood notices are incomplete\n' "$file" "$blood_home" >&2
    fi
done

# The binary goes last: a new hmm never runs before its data is there.
(cd "$stage" && { find share -type f | sort; printf 'bin/hmm\n'; }) > "$stage/installed-files"
printf '==> Installing to %s\n' "$prefix"
mkdir -p "$share"
# Write the list first, with the old entries, so an interrupted run can still be removed.
sort -u "$stage/installed-files" "$manifest" 2> /dev/null > "$stage/all" || cp "$stage/installed-files" "$stage/all"
cp "$stage/all" "$manifest"
while IFS= read -r file; do
    mkdir -p "$(dirname "$prefix/$file")"
    cp "$stage/$file" "$prefix/$file.new.$$"
    case $file in bin/hmm | share/hmm/uninstall.sh) chmod 755 "$prefix/$file.new.$$" ;; *) chmod 644 "$prefix/$file.new.$$" ;; esac
    mv -f "$prefix/$file.new.$$" "$prefix/$file"
done < "$stage/installed-files"
# Files of an older version that this one does not have.
while IFS= read -r file; do
    grep -qxF -- "$file" "$stage/installed-files" || { [[ $file == share/hmm/* && $file != *..* ]] && rm -f "$prefix/$file"; } || true
done < "$stage/all"
cp "$stage/installed-files" "$manifest"

hmm="$prefix/bin/hmm"
status=0
printf '==> hmm health\n'
"$hmm" health || status=$?

q="'"
quoted="'${hmm//$q/$q\\$q$q}'"
fish=${hmm//\\/\\\\}
fish="'${fish//$q/\\$q}'"
cat << EOF

Next steps. This script changed no shell file.
  1. Import your history:   $quoted import smcli      (or: import atuin)
  2. Add ONE line to the end of your shell's startup file:
       zsh   (~/.zshrc):                   eval "\$($quoted shell-init zsh)"
       bash  (~/.bashrc):                  eval "\$($quoted shell-init bash)"
       fish  (~/.config/fish/config.fish): $fish shell-init fish | source
  3. Optional, the picker keys (all are off now):   $quoted init
EOF
[[ :$PATH: == *":$prefix/bin:"* ]] || printf '  %s/bin is not on your PATH. Add it to type "hmm".\n' "$prefix"
printf 'To uninstall: %s\n' "'${share//$q/$q\\$q$q}/uninstall.sh' --prefix '${prefix//$q/$q\\$q$q}'"
((status == 0)) || die "hmm is installed, but 'hmm health' reports a problem (see above)"
