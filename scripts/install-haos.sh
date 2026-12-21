#!/usr/bin/env bash
set -euo pipefail

usage() {
    echo "Usage: $0 [--restart] [-p PORT] [USER@]HOST"
}

ssh_options=(-T)
restart=false
while (( $# )); do
    case "$1" in
        --restart) restart=true ;;
        -p)
            [[ ${2:-} =~ ^[0-9]+$ ]] || { usage >&2; exit 2; }
            ssh_options+=(-p "$2")
            shift
            ;;
        -h|--help) usage; exit 0 ;;
        -*) usage >&2; exit 2 ;;
        *) break ;;
    esac
    shift
done
[[ $# == 1 && -n $1 ]] || { usage >&2; exit 2; }

archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
COPYFILE_DISABLE=1 tar -cf "$archive" --exclude=__pycache__ --exclude="*.py[co]" \
    --exclude=.pytest_cache --exclude=.ruff_cache \
    -C "$(dirname "$0")/../custom_components" uma
size=$(wc -c < "$archive")

# SSH carries the archive on stdin. Keep the remote commands compatible with BusyBox.
ssh "${ssh_options[@]}" -- "$1" "restart=$restart size=$((size))" '
set -eu
for config in /homeassistant /config /mnt/data/supervisor/homeassistant; do
    if [ -f "$config/configuration.yaml" ]; then break; fi
done
if [ ! -f "$config/configuration.yaml" ]; then
    echo "Cannot find Home Assistant configuration.yaml" >&2
    exit 1
fi

mkdir -p "$config/custom_components"
cd "$config/custom_components"
stage=$(mktemp -d .uma.XXXXXX)
cleanup() {
    if [ ! -e uma ] && { [ -d "$stage/previous" ] || [ -L "$stage/previous" ]; }; then
        mv "$stage/previous" uma || return 1
    fi
    rm -rf "$stage"
}
trap cleanup EXIT
trap "exit 1" HUP INT TERM

cat > "$stage/upload.tar"
if [ "$(wc -c < "$stage/upload.tar")" -ne "$size" ]; then
    echo "Incomplete upload" >&2
    exit 1
fi
tar -xof "$stage/upload.tar" -C "$stage"
if [ ! -f "$stage/uma/manifest.json" ]; then
    echo "Missing custom_components/uma/manifest.json in the upload" >&2
    exit 1
fi
if [ -d uma ] || [ -L uma ]; then mv uma "$stage/previous"; fi
mv "$stage/uma" uma
echo "Installed Uma in $config/custom_components/uma"
if "$restart"; then
    ha core restart
else
    echo "Restart Home Assistant to load the changes."
fi
' < "$archive"
