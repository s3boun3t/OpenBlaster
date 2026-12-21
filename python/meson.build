# SPDX-License-Identifier: GPL-2.0-only
# Freeze the bytes Ninja will actually compile, even with preserved mtimes.
native_inputs = custom_target('native-inputs',
  input: ['pipewire_writer.c', 'meter_peaks.c', 'peq.c'],
  output: ['pipewire_writer.c', 'meter_peaks.c', 'peq.c'],
  command: [py, proof, 'snapshot', meson.project_build_root(), 'native'],
  build_always_stale: true)

# Loaded by ctypes, without a lib prefix or a Python extension suffix.
writer = shared_module('pipewire_writer', native_inputs,
  name_prefix: '',
  # Distribute the same stripped module that the release tests exercise.
  link_args: get_option('buildtype') == 'release' ? ['-Wl,-s'] : [],
  dependencies: [dependency('libpipewire-0.3', method: 'pkg-config'),
                 meson.get_compiler('c').find_library('m')],
  c_args: ['-fno-fast-math', '-ffp-contract=off', '-ffile-prefix-map=' + meson.project_source_root() + '=.'])

native_proof = custom_target('native-proof',
  output: 'native-proof.json', input: [writer, native_inputs],
  command: [py, proof, 'seal', meson.project_build_root(), 'native'])
