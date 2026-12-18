# SPDX-License-Identifier: GPL-2.0-only
"""Install and uninstall against a disposable user prefix."""

import json
import os
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[2]


class UserInstallationTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.prefix = self.home / "isolated prefix"
        self.env = dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / ".config"))

    def command(self, *args, env=None, check=True):
        return subprocess.run(args, cwd=self.home, env=env or self.env, check=check,
                              text=True, capture_output=True, timeout=30)

    def invoke(self, script, *, env=None, check=True):
        return self.command("/bin/sh", str(ROOT / script), "--prefix", str(self.prefix), env=env, check=check)

    def test_repeat_install_launch_and_preserve_unmanaged_data_on_uninstall(self):
        config = self.home / ".config/open-blaster"
        config.mkdir(parents=True)
        preference = config / "preferences.json"
        preference.write_text("unchanged", encoding="utf-8")
        preference.chmod(0o600)
        for _ in range(2):
            self.invoke("install.sh")
        launcher = self.prefix / "bin/open-blaster"
        version = (ROOT / "VERSION").read_text(encoding="ascii").strip()
        self.assertEqual(self.command(str(launcher), "--version").stdout.strip(), f"Open Blaster {version}")
        desktop = self.prefix / "share/applications/org.openblaster.OpenBlaster.desktop"
        self.assertIn(f'Exec="{launcher}"', desktop.read_text())
        self.assertEqual(json.loads(self.command(str(launcher), "--demo", "--releve").stdout)["card"]["key"], "ae9")
        third_party = self.prefix / "share/open-blaster/third-party"
        third_party.write_text("keep", encoding="utf-8")
        for _ in range(2):
            self.invoke("uninstall.sh")
        self.assertFalse(launcher.exists())
        self.assertFalse(desktop.exists())
        self.assertEqual(preference.read_text(), "unchanged")
        self.assertEqual(stat.S_IMODE(preference.stat().st_mode), 0o600)
        self.assertEqual(third_party.read_text(), "keep")

    def test_build_sets_catalog_read_permission_independently_of_msgfmt(self):
        stage = self.home / "stage"
        self.command("/usr/bin/python3", "-B", "-c",
                     "from pathlib import Path; from runtime import build_runtime; import sys; "
                     "build_runtime(Path(sys.argv[1]))",
                     str(stage), env=dict(self.env, PYTHONPATH=str(ROOT / "packaging")))
        catalog = stage / "locale/fr/LC_MESSAGES/openblaster.mo"
        self.assertEqual(stat.S_IMODE(catalog.stat().st_mode), 0o644)

    def test_upgrade_replaces_an_owned_file_with_the_new_build(self):
        self.invoke("install.sh")
        launcher = self.prefix / "bin/open-blaster"
        desktop = self.prefix / "share/applications/org.openblaster.OpenBlaster.desktop"
        before = desktop.read_bytes()
        env = dict(self.env, PYTHONPATH=str(ROOT / "packaging"))
        self.command("/usr/bin/python3", "-B", "-c", r"""
from pathlib import Path
import sys
from unittest.mock import patch
from runtime import desktop_entry
from user_install import operate

def new_entry(command):
    return desktop_entry(command).replace(b"Name=Open Blaster\n", b"Name=Open Blaster upgrade\n")

with patch("user_install.desktop_entry", new_entry):
    operate("install", Path(sys.argv[1]), Path(sys.argv[2]))
""", str(self.prefix / "share"), str(launcher), env=env)
        self.assertEqual(desktop.read_bytes(), before.replace(b"Name=Open Blaster\n", b"Name=Open Blaster upgrade\n"))
        self.invoke("uninstall.sh")
        self.assertFalse(desktop.exists())

    def test_unowned_entry_and_symlink_are_refused(self):
        launcher = self.prefix / "bin/open-blaster"
        launcher.parent.mkdir(parents=True)
        launcher.write_text("owned elsewhere", encoding="utf-8")
        result = self.invoke("install.sh", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unowned", result.stderr)
        self.assertEqual(launcher.read_text(), "owned elsewhere")
        self.assertFalse((self.prefix / "share/open-blaster").exists())
        launcher.unlink()
        other = self.home / "outside"
        other.mkdir()
        launcher.parent.rmdir()
        launcher.parent.symlink_to(other, target_is_directory=True)
        result = self.invoke("install.sh", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlinks", result.stderr)
        self.assertFalse((other / "open-blaster").exists())

    def test_failed_upgrade_leaves_previous_files_and_refuses_modified_files(self):
        self.invoke("install.sh")
        launcher = self.prefix / "bin/open-blaster"
        transport = self.prefix / "share/open-blaster/python/pipewire_writer.so"
        before = launcher.read_bytes(), transport.read_bytes()
        broken = self.home / "broken-build"
        broken.mkdir()
        cc = broken / "cc"
        cc.write_text("#!/bin/sh\nexit 42\n", encoding="utf-8")
        cc.chmod(0o755)
        env = dict(self.env, PATH=f"{broken}:{self.env['PATH']}")
        result = self.invoke("install.sh", env=env, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("42", result.stderr)
        self.assertEqual((launcher.read_bytes(), transport.read_bytes()), before)
        launcher.write_text("edited", encoding="utf-8")
        self.assertNotEqual(self.invoke("uninstall.sh", check=False).returncode, 0)
        self.assertEqual(launcher.read_text(), "edited")
        self.assertEqual(transport.read_bytes(), before[1])
