# SPDX-License-Identifier: GPL-2.0-only
catalog = custom_target('catalogue-fr',
  input: 'openblaster-python-fr.po',
  output: 'openblaster.mo',
  command: [find_program('msgfmt'), '--check', '--statistics', '-o', '@OUTPUT@', '@INPUT@'],
  build_by_default: true)
