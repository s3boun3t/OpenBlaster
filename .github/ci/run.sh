#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail
test ! -e /dev/snd
mkdir -p /tmp/home /tmp/runtime /tmp/.X11-unix
chmod 700 /tmp/runtime
export HOME=/tmp/home XDG_RUNTIME_DIR=/tmp/runtime PIPEWIRE_RUNTIME_DIR=/tmp/runtime
export PULSE_SERVER=unix:/tmp/no-pulse ALSA_CONFIG_PATH=/dev/null
export DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/no-bus GIO_USE_VFS=local
export GSETTINGS_BACKEND=memory GTK_A11Y=none GSK_RENDERER=cairo GDK_BACKEND=x11
export OPENBLASTER_TEST_XVFB=1 PYTHONDONTWRITEBYTECODE=1
export LC_ALL=C.UTF-8 LANGUAGE=fr SOURCE_DATE_EPOCH=1767225600 CC=gcc
cd /src

case "$1" in
  compile)
    for private in SbAe9-Kit-main.zip SbAe9-SBC-main.zip; do
      if [[ -e "$private" || -L "$private" ]]; then
        printf 'Private upstream archive in CI source: %s\n' "$private" >&2
        exit 1
      fi
    done
    python3 -B tools/prepare-public-alpha.py --check-public
    python3 -B -c 'import sys, gi; print(sys.version, gi.__version__, sys._is_gil_enabled()); assert sys.version_info >= (3, 14)'
    cat /etc/os-release
    meson --version
    ninja --version
    meson setup /tmp/build --wrap-mode=nodownload
    meson compile -C /tmp/build -v test-root
    OPENBLASTER_DISTRIBUTION_BUILD=/tmp/build python3 -B -m unittest discover -s python/tests -p test_distribution.py -v
    python3 -B .github/ci/verify-runtime.py /tmp/build
    python3 -B packaging/build-deb.py --build-dir /tmp/build --output-dir /tmp/build/packages
    tar -czf /artifacts/runtime.tar.gz -C /tmp/build stage stage.json test-root test-root.json packages
    ;;
  reproduce)
    python3 -B .github/ci/verify-runtime.py /runtime
    sha256sum --quiet -c SHA256SUMS
    python3 -B tools/prepare-public-alpha.py --verify --destination /src
    # Rebuild from the extracted archive alone. The disposable copy also lets
    # us mutate compilation inputs with preserved timestamps for M4-R1.
    cp -a /src /tmp/reproduction-source
    cd /tmp/reproduction-source
    meson setup /tmp/reproduction --wrap-mode=nodownload
    meson compile -C /tmp/reproduction -v stage
    python3 -B packaging/build-deb.py --build-dir /tmp/reproduction --output-dir /tmp/rebuilt
    cmp /tmp/reproduction/stage.json /runtime/stage.json
    cmp /tmp/rebuilt/*.deb /runtime/packages/*.deb
    sha256sum /tmp/rebuilt/*.deb
    python3 -IB python/tests/check_build_proof.py /tmp/reproduction-source /tmp/reproduction
    cmp /tmp/reproduction/stage.json /runtime/stage.json
    sha256sum --quiet -c SHA256SUMS
    ;;
  *)
    python3 -B .github/ci/verify-runtime.py /runtime
    cd /app
    export PYTHONPATH=/app/python:/app/python/tests OPENBLASTER_TEST_RECEIPT=/runtime/test-root.json
    case "$1" in
      demo) bash python/tests/run-isolated.sh --inside meson smoke demo ;;
      dejavu|noto)
        for language in fr en; do
          bash python/tests/run-isolated.sh --inside meson gtk "$language-$1"
        done
        ;;
      route|mixer|rate|metadata) bash python/tests/run-isolated.sh --inside meson pipewire "$1" ;;
      package)
        package=(/runtime/packages/*.deb)
        test "${#package[@]}" = 1
        dpkg-deb -f "${package[0]}" Package Version Architecture Depends
        test "$(dpkg-deb -f "${package[0]}" Architecture)" = "$(dpkg --print-architecture)"
        version=$(cat VERSION)
        test "$(dpkg-deb -f "${package[0]}" Version)" = "$(printf '%s' "$version" | sed 's/-/~/')"
        dpkg-deb -x "${package[0]}" /tmp/openblaster-deb
        python3 -B - /runtime/stage.json <<'PY'
import hashlib, json, stat, sys
from pathlib import Path
root = Path("/tmp/openblaster-deb")
files = {}
for path in root.rglob("*"):
    assert not path.is_symlink()
    if path.is_file() and not path.is_relative_to(root / "usr/share/doc/open-blaster"):
        files[str(path.relative_to(root))] = [hashlib.sha256(path.read_bytes()).hexdigest(),
                                              stat.S_IMODE(path.stat().st_mode)]
assert files == json.loads(Path(sys.argv[1]).read_bytes())
print(len(files), "Debian payload fingerprints and modes verified")
PY
        desktop-file-validate /tmp/openblaster-deb/usr/share/applications/org.openblaster.OpenBlaster.desktop
        test "$(/tmp/openblaster-deb/usr/bin/open-blaster --version)" = "Open Blaster $version"
        /tmp/openblaster-deb/usr/bin/open-blaster --demo --releve | python3 -c \
          'import json,sys; assert json.load(sys.stdin)["simulated"]'
        xvfb-run -a env -u PYTHONPATH python3 -B python/tests/check_installed_catalog.py /tmp/openblaster-deb/usr/lib/open-blaster
        lintian "${package[0]}"
        cp "${package[0]}" /artifacts/
        (cd /artifacts && sha256sum -- *.deb > SHA256SUMS && sha256sum --quiet -c SHA256SUMS)
        ;;
      *) printf 'Unknown CI stage: %s\n' "$1" >&2; exit 2 ;;
    esac
    ;;
esac
