"""Acceptance scenarios for config loading and LaunchAgent rendering."""

import json
import plistlib
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brew_autoupgrade import config as config_mod
from brew_autoupgrade import launchd
from brew_autoupgrade.paths import LABEL, Paths


def _walk_strings(value: object) -> list[str]:
    """Return every string nested anywhere in a plist value."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _walk_strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _walk_strings(item)]
    return []


class ConfigFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.path = Paths(self.home).config

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_yields_defaults(self):
        config = config_mod.load(self.path)
        self.assertEqual(config, config_mod.Config())
        self.assertEqual(config.post_upgrade_commands, ())

    def test_saved_config_round_trips(self):
        config = config_mod.Config(post_upgrade_commands=(("mise", "upgrade", "--yes"),))
        config_mod.save(self.path, config)
        self.assertEqual(config_mod.load(self.path), config)

    def test_malformed_json_is_reported_as_config_error(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(self.path)

    def test_empty_command_argv_is_rejected(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"post_upgrade_commands": [[]]}), encoding="utf-8")
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(self.path)

    def test_command_entry_that_is_not_a_list_is_rejected(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"post_upgrade_commands": ["mise upgrade"]}), encoding="utf-8")
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(self.path)

    def test_non_object_file_is_rejected(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("[]", encoding="utf-8")
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(self.path)

    def test_non_string_argv_element_is_rejected(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"post_upgrade_commands": [[1, None, True]]}), encoding="utf-8")
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(self.path)

    def test_saved_json_has_the_documented_shape(self):
        config_mod.save(self.path, config_mod.Config(post_upgrade_commands=(("mise", "upgrade", "--yes"),)))
        self.assertEqual(
            json.loads(self.path.read_text(encoding="utf-8")),
            {"post_upgrade_commands": [["mise", "upgrade", "--yes"]]},
        )

    def test_save_leaves_no_temporary_file(self):
        config_mod.save(self.path, config_mod.Config())
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), ["config.json"])

    def test_saved_config_is_readable_only_by_the_owner(self):
        # The file holds configured argv, which may carry a token.
        config_mod.save(self.path, config_mod.Config(post_upgrade_commands=(("mise", "upgrade"),)))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)


class LaunchAgent(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.paths = Paths(self.home)
        self.program = self.home / "src" / "bin" / "brew-autoupgrade"

    def tearDown(self):
        self.tmp.cleanup()

    def test_rendered_plist_runs_the_runner_on_the_requested_schedule(self):
        plist = launchd.render(self.program, self.paths, 3, 15)
        self.assertEqual(plist["Label"], LABEL)
        self.assertEqual(plist["ProgramArguments"], [str(self.program), "run"])
        self.assertEqual(plist["StartCalendarInterval"], {"Hour": 3, "Minute": 15})
        self.assertEqual(plist["RunAtLoad"], False)
        self.assertEqual(plist["StandardOutPath"], str(self.paths.launchd_log))
        self.assertEqual(plist["StandardErrorPath"], str(self.paths.launchd_log))

    def test_rendered_plist_only_references_the_given_home(self):
        plist = launchd.render(self.program, self.paths, launchd.DEFAULT_HOUR, launchd.DEFAULT_MINUTE)
        text = json.dumps(plist)
        self.assertNotIn("/opt/homebrew", text)
        # ProgramArguments is a list and holds the only path launchd runs, so
        # walk nested values instead of only the top-level strings.
        for value in _walk_strings(plist):
            if value.startswith("/"):
                self.assertTrue(value.startswith(str(self.home)), value)

    def test_written_plist_is_valid_and_reloadable(self):
        launchd.write(self.paths, self.program, 4, 0)
        with self.paths.plist.open("rb") as handle:
            loaded = plistlib.load(handle)
        self.assertEqual(loaded["Label"], LABEL)
        self.assertTrue(self.paths.log_dir.is_dir())

    def test_domain_targets_the_current_uid(self):
        self.assertTrue(launchd.domain().startswith("gui/"))


if __name__ == "__main__":
    unittest.main()
