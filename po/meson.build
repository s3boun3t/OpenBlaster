# SPDX-License-Identifier: GPL-2.0-only
catalog_input = custom_target('catalog-input',
  input: 'openblaster-python-fr.po', output: 'openblaster-python-fr.po',
  command: [py, proof, 'snapshot', meson.project_build_root(), 'catalog'],
  build_always_stale: true)
catalog = custom_target('catalogue-fr',
  input: catalog_input,
  output: 'openblaster.mo',
  command: [find_program('msgfmt'), '--check', '--statistics', '-o', '@OUTPUT@', '@INPUT@'],
  build_by_default: true)

catalog_proof = custom_target('catalog-proof',
  output: 'catalog-proof.json', input: [catalog, catalog_input],
  command: [py, proof, 'seal', meson.project_build_root(), 'catalog'])
