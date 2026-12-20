# SPDX-License-Identifier: GPL-2.0-only
project('open-blaster', 'c',
  version: files('VERSION'),
  license: 'GPL-2.0-only',
  meson_version: '>=1.10.0',
  default_options: ['buildtype=release', 'optimization=2', 'c_std=gnu11',
                    'warning_level=2', 'werror=true'])

py = find_program('/usr/bin/python3')
proof = ['-I', '-B', files('packaging/build_proof.py')]
configure_file(output: 'compile-config.json',
  input: files('VERSION', 'meson.build', 'python/meson.build', 'po/meson.build',
               'packaging/build_proof.py'),
  command: [py, proof, 'configuration'], capture: true)
subdir('python')
subdir('po')

# Reconcile the manifest on every invocation, writing only changed files.
prepare = ['-I', '-B', files('packaging/meson_stage.py'), meson.project_build_root()]
stage = custom_target('stage',
  output: 'stage.json', depends: [native_proof, catalog_proof],
  command: [py, prepare, 'stage'], build_by_default: true, build_always_stale: true)
test_root = custom_target('test-root',
  output: 'test-root.json', depends: stage,
  command: [py, prepare, 'test-root'], build_always_stale: true)

test('build-products', py, args: [prepare, 'check-products'], depends: test_root)

cases = {'smoke': ['demo'], 'gtk': ['fr-noto', 'en-noto', 'fr-dejavu', 'en-dejavu'],
         'pipewire': ['route', 'mixer', 'rate', 'metadata']}
fs = import('fs')
if fs.is_file('SbAe9-Kit-main.zip') and fs.is_file('SbAe9-SBC-main.zip')
  cases += {'kit': ['manifest']}
else
  message('Kit comparison unavailable without both private source archives')
endif
foreach group, names : cases
  foreach name : names
    test(name, py, args: [prepare, 'run', group, name], suite: group,
         depends: test_root, timeout: 300, is_parallel: false)
  endforeach
endforeach
