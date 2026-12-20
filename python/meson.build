# SPDX-License-Identifier: GPL-2.0-only
# Loaded by ctypes, without a lib prefix or a Python extension suffix.
writer = shared_module('pipewire_writer', 'pipewire_writer.c', 'meter_peaks.c',
  name_prefix: '',
  # Distribute the same stripped module that the release tests exercise.
  link_args: get_option('buildtype') == 'release' ? ['-Wl,-s'] : [],
  dependencies: dependency('libpipewire-0.3', method: 'pkg-config'),
  c_args: ['-ffile-prefix-map=' + meson.project_source_root() + '=.'])
