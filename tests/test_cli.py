"""Acceptance scenarios for the CLI entry point."""

import contextlib
import io
import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brew_autoupgrade import cli, launchd
from brew_autoupgrade.paths import Paths


class Status(unittest.TestCase):
    def test_unreadable_archive_keeps_current_log(self):
        with tempfile.TemporaryDirectory() as home:
            paths = Paths(Path(home))
            paths.log_dir.mkdir(parents=True)
            archive = paths.log_file.with_suffix(".log.1")
            archive.write_text("older run\n", encoding="utf-8")
            archive.chmod(0)
            paths.log_file.write_text(
                "2026-01-01 00:00:00 === start ===\n2026-01-01 00:00:01 === done ===\n",
                encoding="utf-8",
            )
            previous_home = os.environ.get("HOME")
            output = io.StringIO()
            try:
                os.environ["HOME"] = home
                with contextlib.redirect_stdout(output):
                    self.assertEqual(cli.main(["status", "--verbose"]), 0)
            finally:
                if previous_home is None:
                    del os.environ["HOME"]
                else:
                    os.environ["HOME"] = previous_home
            self.assertIn("succeeded", output.getvalue())
            self.assertIn("Log archive is unreadable", output.getvalue())
            self.assertNotIn("older run", output.getvalue())


class Schedule(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.paths = Paths(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_plist_yields_the_default_schedule(self):
        self.assertEqual(
            cli.installed_schedule(self.paths),
            (launchd.DEFAULT_HOUR, launchd.DEFAULT_MINUTE),
        )

    def test_existing_plist_schedule_is_reused(self):
        launchd.write(self.paths, self.home / "prog", 5, 45)
        self.assertEqual(cli.installed_schedule(self.paths), (5, 45))

    def test_corrupt_plist_falls_back_to_the_default_schedule(self):
        self.paths.plist.parent.mkdir(parents=True, exist_ok=True)
        self.paths.plist.write_bytes(b"not a plist")
        self.assertEqual(
            cli.installed_schedule(self.paths),
            (launchd.DEFAULT_HOUR, launchd.DEFAULT_MINUTE),
        )

    def test_plist_with_an_array_interval_falls_back_to_defaults(self):
        self.paths.plist.parent.mkdir(parents=True, exist_ok=True)
        with self.paths.plist.open("wb") as handle:
            plistlib.dump({"StartCalendarInterval": [{"Hour": 3, "Minute": 5}]}, handle)
        self.assertEqual(
            cli.installed_schedule(self.paths),
            (launchd.DEFAULT_HOUR, launchd.DEFAULT_MINUTE),
        )

    def test_non_integer_schedule_values_fall_back_to_defaults(self):
        # A plist edited by hand or written by another tool must not crash install.
        for value in ("x", [3], {"hour": 3}):
            with self.subTest(value=value):
                self.paths.plist.parent.mkdir(parents=True, exist_ok=True)
                with self.paths.plist.open("wb") as handle:
                    plistlib.dump({"StartCalendarInterval": {"Hour": value, "Minute": 0}}, handle)
                self.assertEqual(
                    cli.installed_schedule(self.paths),
                    (launchd.DEFAULT_HOUR, launchd.DEFAULT_MINUTE),
                )


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.paths = Paths(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_install_without_flags_keeps_the_schedule_already_in_the_plist(self):
        launchd.write(self.paths, self.home / "prog", 6, 30)
        with (
            mock.patch("brew_autoupgrade.cli._paths", return_value=self.paths),
            mock.patch("brew_autoupgrade.launchd.bootstrap"),
        ):
            code = cli.main(["install"])
        self.assertEqual(code, 0)
        self.assertEqual(cli.installed_schedule(self.paths), (6, 30))
        self.assertTrue(self.paths.config.exists())

    def test_install_with_flags_sets_the_schedule(self):
        with (
            mock.patch("brew_autoupgrade.cli._paths", return_value=self.paths),
            mock.patch("brew_autoupgrade.launchd.bootstrap"),
        ):
            code = cli.main(["install", "--hour", "2", "--minute", "15"])
        self.assertEqual(code, 0)
        self.assertEqual(cli.installed_schedule(self.paths), (2, 15))

    def test_out_of_range_schedule_is_refused(self):
        with (
            mock.patch("brew_autoupgrade.cli._paths", return_value=self.paths),
            mock.patch("brew_autoupgrade.launchd.bootstrap"),
        ):
            code = cli.main(["install", "--hour", "25"])
        self.assertEqual(code, 1)
        self.assertFalse(self.paths.plist.exists())

    def test_install_copies_the_program_outside_the_checkout(self):
        with (
            mock.patch("brew_autoupgrade.cli._paths", return_value=self.paths),
            mock.patch("brew_autoupgrade.launchd.bootstrap"),
        ):
            code = cli.main(["install"])
        self.assertEqual(code, 0)
        self.assertTrue(self.paths.program.is_file())
        self.assertTrue((self.paths.install_dir / "brew_autoupgrade" / "cli.py").is_file())
        with self.paths.plist.open("rb") as handle:
            plist = plistlib.load(handle)
        self.assertEqual(plist["ProgramArguments"][0], str(self.paths.program))
        checkout = Path(__file__).resolve().parent.parent
        self.assertNotIn(str(checkout), str(self.paths.program))

    def test_install_copy_replaces_a_previous_copy(self):
        with (
            mock.patch("brew_autoupgrade.cli._paths", return_value=self.paths),
            mock.patch("brew_autoupgrade.launchd.bootstrap"),
        ):
            self.assertEqual(cli.main(["install"]), 0)
            self.assertEqual(cli.main(["install"]), 0)
        self.assertTrue(self.paths.program.is_file())
        self.assertFalse(self.paths.install_dir.with_name("brew-autoupgrade.new").exists())


class RunWithBadConfig(unittest.TestCase):
    def test_bad_config_is_logged_and_returns_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            paths.config.parent.mkdir(parents=True, exist_ok=True)
            paths.config.write_text("{not json", encoding="utf-8")
            with mock.patch("brew_autoupgrade.cli._paths", return_value=paths):
                code = cli.main(["run"])
            self.assertEqual(code, 1)
            self.assertIn("not valid JSON", paths.log_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
