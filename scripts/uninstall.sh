#!/bin/bash
# Removes the files that install.sh wrote. History and config stay, unless --purge.
#
# Usage: uninstall.sh [--prefix DIR] [--purge]   (default ~/.local)
set -euo pipefail

prefix="$HOME/.local"
purge=""
while (($#)); do
    case $1 in
        --prefix) prefix=${2:?--prefix needs a directory}; shift 2 ;;
        --purge) purge=1; shift ;;
        -h | --help) sed -n '2,4p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) printf 'uninstall.sh: unknown option %s (see --help)\n' "$1" >&2; exit 2 ;;
    esac
done
[[ $prefix == /* ]] || prefix="$PWD/$prefix"

manifest="$prefix/share/hmm/installed-files"
# XDG ignores a relative value; hmm does too.
xdg() { [[ ${1-} == /* ]] && printf '%s/hmm\n' "$1" || printf '%s/hmm\n' "$HOME/$2"; }
config="$(xdg "${XDG_CONFIG_HOME-}" .config)"
state="$(xdg "${XDG_STATE_HOME-}" .local/state)"
cache="$(xdg "${XDG_CACHE_HOME-}" .cache)"

# Schedules name this binary. They are reported, not removed.
schedules=()
for file in "$HOME"/Library/LaunchAgents/hmm.workflow.*.plist "${config%/hmm}"/systemd/user/hmm-workflow-*.service; do
    [[ -f $file ]] && grep -qF -- "$prefix/bin/hmm" "$file" && schedules+=("$file")
done

if [[ -f $manifest ]]; then
    files=()
    while IFS= read -r file; do files+=("$file"); done < "$manifest"
    for file in "${files[@]}"; do
        [[ ($file == bin/hmm || $file == share/hmm/*) && $file != *..* ]] || continue
        rm -f "$prefix/$file"
    done
    rm -f "$manifest"
    # Only folders that held an installed file, and only when empty.
    for file in "${files[@]}"; do
        dir=${file%/*}
        while [[ $dir == share/hmm* && $file != *..* ]]; do
            rmdir "$prefix/$dir" 2> /dev/null || true
            dir=${dir%/*}
        done
    done
    printf 'Removed hmm from %s.\n' "$prefix"
else
    printf 'No installation list in %s: no program file removed.\n' "$prefix/share/hmm"
    [[ -n $purge ]] || exit 1
fi

if ((${#schedules[@]})); then
    printf '\nWARNING: these schedules still start the removed program. Unload and delete them\n(or install again and run "hmm workflow unschedule NAME"):\n'
    printf '  %s\n' "${schedules[@]}"
else
    printf 'If you scheduled workflows ("hmm workflow list"), remove the schedules too.\n'
fi
printf 'Delete the "hmm shell-init" line from your shell startup file. This script changed no shell file.\n'

if [[ -n $purge ]]; then
    printf '\n--purge deletes these folders, with your history, config and saved workflows:\n'
    printf '  %s\n' "$config" "$state" "$cache"
    printf 'Delete them? [y/N] '
    answer=""
    read -r answer || true
    if [[ $answer == [yY] || $answer == [yY][eE][sS] ]]; then
        rm -rf -- "$config" "$state" "$cache"
        printf 'Deleted.\n'
    else
        printf '\nKept.\n'
    fi
else
    printf 'Kept your history (%s) and config (%s).\n' "$state" "$config"
fi
