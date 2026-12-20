#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail

if [[ ${1:-} != --inside ]]; then
    root=$(CDPATH="" cd -- "$(dirname -- "$0")/../.." && pwd)
    case ${1:-} in
        meson)
            test "$(basename "$root")" = test-root
            test -f "$root/../test-root.json"
            ;;
        distribution) test -f "$root/packaging/meson_stage.py" ;;
        *) printf 'Use meson test -C BUILD or %s distribution\n' "$0" >&2; exit 2 ;;
    esac
    mounts=()
    for path in /bin /sbin /lib /lib64; do
        if [[ -L $path ]]; then
            mounts+=(--symlink "$(readlink "$path")" "$path")
        elif [[ -d $path ]]; then
            mounts+=(--ro-bind "$path" "$path")
        fi
    done
    for config in /etc/pipewire /etc/wireplumber /usr/share/pipewire/pipewire.conf.d; do
        if [[ -d $config ]]; then
            mounts+=(--tmpfs "$config")
        fi
    done
    sandbox=(
        --die-with-parent --unshare-pid --unshare-net --unshare-ipc
        --ro-bind /usr /usr --ro-bind /etc /etc "${mounts[@]}"
        --proc /proc --dev /dev --tmpfs /run --tmpfs /tmp
        --dir /tmp/home --dir /tmp/runtime --dir /tmp/.X11-unix
        --ro-bind "$root" /app --chdir /app --clearenv
        --setenv PATH /usr/bin:/bin --setenv LC_ALL C.UTF-8 --setenv LANGUAGE fr
        --setenv HOME /tmp/home --setenv XDG_RUNTIME_DIR /tmp/runtime
        --setenv PIPEWIRE_RUNTIME_DIR /tmp/runtime --setenv PULSE_SERVER unix:/tmp/no-pulse
        --setenv ALSA_CONFIG_PATH /dev/null --setenv DBUS_SYSTEM_BUS_ADDRESS unix:path=/run/no-bus
        --setenv GIO_USE_VFS local
        --setenv GSETTINGS_BACKEND memory --setenv GTK_A11Y none --setenv GSK_RENDERER cairo
        --setenv GDK_BACKEND x11 --setenv OPENBLASTER_TEST_XVFB 1
        --setenv PYTHONPATH /app/python:/app/python/tests --setenv PYTHONDONTWRITEBYTECODE 1
    )
    if [[ -d /usr/lib/open-blaster ]]; then sandbox+=(--tmpfs /usr/lib/open-blaster); fi
    if [[ -f /usr/bin/open-blaster ]]; then sandbox+=(--ro-bind /dev/null /usr/bin/open-blaster); fi
    if [[ $1 == meson ]]; then
        sandbox+=(--ro-bind "$root/../test-root.json" /tmp/test-root.json
                  --setenv OPENBLASTER_TEST_RECEIPT /tmp/test-root.json)
    fi
    exec bwrap "${sandbox[@]}" bash python/tests/run-isolated.sh --inside "$@"
fi

shift
test ! -e /dev/snd
test "$HOME" = /tmp/home
if [[ ${1:-} == distribution ]]; then
    test -f /app/packaging/meson_stage.py
    test "$PWD" = /app
    exec /usr/bin/python3 -B -m unittest discover -s python/tests -p test_distribution.py -v
fi
if [[ ${1:-} != meson ]]; then
    printf 'A verified Meson test root is required.\n' >&2
    exit 2
fi
test "$PWD" = /app
shift
: "${OPENBLASTER_TEST_RECEIPT:?Missing Meson test-root receipt}"

export OPENBLASTER_TEST_PEAKS=/app/python/pipewire_writer.so
/usr/bin/python3 -IB python/tests/check_build.py "$OPENBLASTER_TEST_PEAKS" /app/locale/fr/LC_MESSAGES/openblaster.mo "$OPENBLASTER_TEST_RECEIPT"
case $1 in
    gtk)
        export LANGUAGE=${2%-*} FONTCONFIG_FILE=/tmp/fonts.conf
        family='DejaVu Sans'
        {
            echo '<fontconfig><cachedir>/tmp/font-cache</cachedir>'
            echo '<dir>/usr/share/fonts/truetype/dejavu</dir>'
            if [[ $2 == *-noto ]]; then
                echo '<dir>/usr/share/fonts/truetype/noto</dir>'
                family='Noto Sans'
            fi
            printf '<alias><family>sans-serif</family><prefer><family>%s</family></prefer></alias></fontconfig>\n' "$family"
        } > "$FONTCONFIG_FILE"
        test "$(fc-match --format '%{family}' 'Noto Sans')" = "$family"
        printf 'GTK %s / %s\n' "$LANGUAGE" "$family"
        set -- gtk discover -s python/tests
        ;;
    smoke)
        xvfb-run -a /usr/bin/python3 -IB python/tests/check_installed_catalog.py /app
        set -- demo
        ;;
    kit) exec /usr/bin/python3 -IB python/tests/probe_kit_072.py ;;
    pipewire) ;;
    *) exit 2 ;;
esac
case ${1:-} in
    gtk)
        shift
        export DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/no-session-bus
        gtk=(xvfb-run -a -s "-screen 0 3600x1600x24 -nolisten tcp")
        exec "${gtk[@]}" /usr/bin/python3 -B -W ignore::DeprecationWarning -m unittest "$@"
        ;;
    demo)
        ./open-blaster --demo --releve | /usr/bin/python3 -B -c '
import json, sys
snapshot = json.load(sys.stdin)
assert snapshot["simulated"] and snapshot["card"]["key"] == "ae9"
print("Relevé de simulation AE-9 confirmé.")
'
        # Expand variables in the nested shell.
        # shellcheck disable=SC2016
        exec xvfb-run -a -s "-screen 0 1920x1080x24 -nolisten tcp" bash -c '
            set -eu
            ./open-blaster --demo &
            app=$!
            trap "kill -TERM $app 2>/dev/null || true" EXIT
            timeout 8 xdotool search --sync --onlyvisible --pid "$app" --name "^Open Blaster"
            kill -TERM "$app"
            status=0
            wait "$app" || status=$?
            test "$status" -eq 143
            trap - EXIT
        '
        ;;
    pipewire)
        bench=${2:-}
        case $bench in
            route|rate|metadata) probe=probe.c ;;
            mixer) probe="probe-mixer.c" ;;
            *) printf 'Banc inconnu. Choisir route, rate, metadata ou mixer.\n' >&2; exit 2 ;;
        esac
        temp=$(mktemp -d /tmp/open-blaster-lot1a.XXXXXXXX)
        export HOME=$temp PYTHONPATH=/app/python:/app/python/tests:$temp
        fixtures=python/tests/fixtures/pipewire
        install -m 600 "$fixtures/alsa-null.conf" "$fixtures/banc.py" "$temp/"
        # pkg-config supplies separate compiler and linker arguments.
        # shellcheck disable=SC2046
        cc -std=gnu11 -O2 "$fixtures/$probe" -o "$temp/probe" $(pkg-config --cflags --libs libpipewire-0.3)
        exec dbus-run-session -- /usr/bin/python3 -B "python/tests/${bench}_pipewire.py"
        ;;
    *) printf 'Usage: %s distribution (GTK and PipeWire tests via Meson)\n' "$0" >&2; exit 2 ;;
esac
