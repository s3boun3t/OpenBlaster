#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
set -eu
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec /usr/bin/python3 -B "$source_dir/packaging/user_install.py" uninstall "$@"
