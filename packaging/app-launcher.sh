#!/bin/sh
root=$(dirname "$(readlink -f "$0")")
if [ "$#" -eq 1 ] && [ "$1" = "--version" ]; then
    exec /usr/bin/python3 -B "$root/python/launcher.py" "$@"
fi
exec /usr/bin/python3 -B "$root/python/overview.py" "$@"
