#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail
test ! -e /dev/snd
mkdir -p /tmp/home /tmp/runtime /tmp/.X11-unix locale/fr/LC_MESSAGES
chmod 700 /tmp/runtime
export HOME=/tmp/home XDG_RUNTIME_DIR=/tmp/runtime PIPEWIRE_RUNTIME_DIR=/tmp/runtime
export PULSE_SERVER=unix:/tmp/no-pulse ALSA_CONFIG_PATH=/dev/null
export DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/no-bus GIO_USE_VFS=local
export GSETTINGS_BACKEND=memory GTK_A11Y=none GSK_RENDERER=cairo GDK_BACKEND=x11
export OPENBLASTER_TEST_XVFB=1 PYTHONPATH=/app/python:/app/python/tests PYTHONDONTWRITEBYTECODE=1
export LC_ALL=C.UTF-8 LANGUAGE=fr

case "$1" in
  compile)
    ./tools/construire-ecritures-audio
    msgfmt --check -o locale/fr/LC_MESSAGES/openblaster.mo po/openblaster-python-fr.po
    ;;
  demo) bash python/tests/run-isolated.sh --inside demo ;;
  dejavu|noto)
    config=/tmp/fontconfig-ci.conf
    {
      printf '%s\n' '<?xml version="1.0"?>' '<!DOCTYPE fontconfig SYSTEM "fonts.dtd">' '<fontconfig>'
      printf '%s\n' '<cachedir>/tmp/openblaster-font-cache</cachedir>' '<dir>/usr/share/fonts/truetype/dejavu</dir>'
      if [[ "$1" == noto ]]; then
        printf '%s\n' '<dir>/usr/share/fonts/truetype/noto</dir>'
        family='Noto Sans'
      else
        family='DejaVu Sans'
      fi
      printf '<alias><family>sans-serif</family><prefer><family>%s</family></prefer></alias>\n' "$family"
      printf '%s\n' '</fontconfig>'
    } > "$config"
    resolved=$(FONTCONFIG_FILE="$config" fc-match --format '%{family}' 'Noto Sans')
    test "$resolved" = "$family"
    printf 'GTK font profile: %s\n' "$resolved"
    FONTCONFIG_FILE="$config" bash python/tests/run-isolated.sh --inside gtk discover -s python/tests
    ;;
  route|mixer|rate|metadata) bash python/tests/run-isolated.sh --inside pipewire "$1" ;;
  package)
    package=$(python3 -B packaging/build-deb.py --output-dir /artifacts | tail -1)
    python3 -B packaging/build-deb.py --output-dir /artifacts
    dpkg-deb -f "$package" Package Version Architecture Depends
    test "$(dpkg-deb -f "$package" Architecture)" = "$(dpkg --print-architecture)"
    version=$(cat VERSION)
    test "$(dpkg-deb -f "$package" Version)" = "$(printf '%s' "$version" | sed 's/-/~/')"
    dpkg-deb -x "$package" /tmp/openblaster-deb
    desktop-file-validate /tmp/openblaster-deb/usr/share/applications/org.openblaster.OpenBlaster.desktop
    test "$(/tmp/openblaster-deb/usr/bin/open-blaster --version)" = "Open Blaster $version"
    /tmp/openblaster-deb/usr/bin/open-blaster --demo --releve | python3 -c \
      'import json,sys; assert json.load(sys.stdin)["simulated"]'
    xvfb-run -a env -u PYTHONPATH python3 -B python/tests/check_installed_catalog.py /tmp/openblaster-deb/usr/lib/open-blaster
    (cd /artifacts && sha256sum -- *.deb > SHA256SUMS && sha256sum --quiet -c SHA256SUMS)
    ;;
  *) printf 'Unknown CI stage: %s\n' "$1" >&2; exit 2 ;;
esac
