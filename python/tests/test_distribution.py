# SPDX-License-Identifier: GPL-2.0-only
"""Install and uninstall against a disposable user prefix."""

from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[2]


class UserInstallationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        existing = os.environ.get("OPENBLASTER_DISTRIBUTION_BUILD")
        if existing:
            cls.build = Path(existing)
            return
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.build = Path(temporary.name) / "release build"
        subprocess.run(["meson", "setup", cls.build, ROOT, "--wrap-mode=nodownload"], check=True)
        subprocess.run(["meson", "compile", "-C", cls.build, "stage"], check=True)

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
        reuse = ("--build-dir", self.build) if script == "install.sh" and env is None else ()
        return self.command("/bin/sh", str(ROOT / script), "--prefix", str(self.prefix), *reuse,
                            env=env, check=check)

    def test_version_needs_no_site_packages_or_audio_modules(self):
        result = self.command("/usr/bin/python3", "-B", "-S", str(ROOT / "python/launcher.py"), "--version",
                              check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"Open Blaster {(ROOT / 'VERSION').read_text().strip()}\n")
        query = self.command(str(ROOT / "open-blaster"), "--version",
                             env=dict(self.env, PYTHONPROFILEIMPORTTIME="1"))
        self.assertEqual(query.stdout, result.stdout)
        self.assertIn("import time:", query.stderr)
        self.assertNotRegex(query.stderr, r"(?m)\| +(?:gi|audio|overview|PIL|cairo)(?:\.|$)")

    def test_combined_version_and_invalid_options_keep_parser_order(self):
        env = dict(self.env, OPENBLASTER_BUILD_DIR=str(self.build))
        for launcher in (ROOT / "open-blaster", self.build / "stage/usr/bin/open-blaster"):
            version = self.command(launcher, "--version", env=env).stdout
            self.assertEqual(self.command(launcher, "--demo", "--version", env=env).stdout, version)
            self.assertEqual(self.command(launcher, "--bad-option", env=env, check=False).returncode, 2)
            self.assertIn("--demo", self.command(launcher, "--help", "--version", env=env).stdout)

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

    def test_installed_payload_matches_verified_stage(self):
        self.invoke("install.sh")
        stage = self.build / "stage/usr/lib/open-blaster"
        app = self.prefix / "share/open-blaster"
        for path in stage.rglob("*"):
            if path.is_file():
                dest = app / path.relative_to(stage)
                self.assertEqual(dest.read_bytes(), path.read_bytes())
                self.assertEqual(stat.S_IMODE(dest.stat().st_mode), stat.S_IMODE(path.stat().st_mode))
        self.assertEqual(stat.S_IMODE((app / "locale/fr/LC_MESSAGES/openblaster.mo").stat().st_mode), 0o644)

    def test_upgrade_replaces_an_owned_file_with_the_new_build(self):
        self.invoke("install.sh")
        desktop = self.prefix / "share/applications/org.openblaster.OpenBlaster.desktop"
        expected = desktop.read_bytes()
        manifest = self.prefix / "share/open-blaster/.installed-files.json"
        record = json.loads(manifest.read_bytes())
        desktop.write_bytes(b"old version")
        record["files"]["desktop"] = sha256(desktop.read_bytes()).hexdigest()
        manifest.write_text(json.dumps(record))
        self.invoke("install.sh")
        self.assertEqual(desktop.read_bytes(), expected)
        self.invoke("uninstall.sh")
        self.assertFalse(desktop.exists())

    def test_stale_catalog_requires_explicit_rebuild(self):
        catalog = self.build / "po/openblaster.mo"
        before = catalog.stat()
        self.addCleanup(os.utime, catalog, ns=(before.st_atime_ns, before.st_mtime_ns))
        os.utime(catalog, (1, 1))
        result = self.invoke("install.sh", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Stale or missing catalog compilation proof", result.stderr)
        self.assertEqual(catalog.stat().st_mtime, 1)

    def test_checkout_launcher_requires_verified_build(self):
        launcher = ROOT / "open-blaster"
        for build in (self.home / "missing", ROOT):
            env = dict(self.env, OPENBLASTER_BUILD_DIR=str(build))
            result = self.command(launcher, "--demo", "--releve", env=env, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("compile the Meson build", result.stderr)
        env = dict(self.env, OPENBLASTER_BUILD_DIR=str(self.build))
        result = self.command(launcher, "--demo", "--releve", env=env)
        self.assertTrue(json.loads(result.stdout)["simulated"])

    def test_both_consumers_reject_modified_stage(self):
        writer = self.build / "stage/usr/lib/open-blaster/python/pipewire_writer.so"
        self.addCleanup(writer.write_bytes, writer.read_bytes())
        writer.write_bytes(b"obsolete")
        for result in (self.invoke("install.sh", check=False),
                       self.command("/usr/bin/python3", "-B", ROOT / "packaging/build-deb.py",
                                    "--build-dir", self.build, "--output-dir", self.home, check=False)):
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("modified file", result.stderr)
        self.assertFalse((self.prefix / "bin/open-blaster").exists())
        self.assertFalse(list(self.home.glob("*.deb")))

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
        meson = broken / "meson"
        meson.write_text("#!/bin/sh\nexit 42\n", encoding="utf-8")
        meson.chmod(0o755)
        env = dict(self.env, PATH=f"{broken}:{self.env['PATH']}")
        result = self.invoke("install.sh", env=env, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("42", result.stderr)
        self.assertEqual((launcher.read_bytes(), transport.read_bytes()), before)
        launcher.write_text("edited", encoding="utf-8")
        self.assertNotEqual(self.invoke("install.sh", check=False).returncode, 0)
        self.assertNotEqual(self.invoke("uninstall.sh", check=False).returncode, 0)
        self.assertEqual(launcher.read_text(), "edited")
        self.assertEqual(transport.read_bytes(), before[1])
