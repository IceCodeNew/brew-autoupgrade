"""Exercise both status modes without loading a job."""

from __future__ import annotations

import contextlib
import io
import os
import plistlib
import sys
import tempfile
import time
import unittest
from pathlib import Path

from brew_autoupgrade import cli, config
from brew_autoupgrade.paths import Paths
from brew_autoupgrade.runner import LOG_MAX_BYTES, Logger
from brew_autoupgrade.status import summary


def _report(*messages: str, verbose: bool = False) -> str:
    lines = [f"2026-01-01 04:00:00 {message}" for message in messages]
    return summary("", Path("missing.plist"), lines, verbose=verbose)


class StatusTest(unittest.TestCase):
    def test_nonfatal_tool_warning(self):
        messages = [
            "=== start ===",
            "--- post-upgrade command: mise upgrade --yes",
            "    mise WARN  Error getting latest version for npm:a@1: timed out after 20.00s",
            "    mise WARN  newer pi release ignored by minimum_release_age (24h)",
            "    mise WARN  Could not check 2 tools for updates: npm:a@1, npm:b@2",
            "--- post-upgrade command exit=0",
            "=== done ===",
        ]
        report = summary("state = not running", Path("missing.plist"), [f"2026-01-01 04:00:00 {m}" for m in messages])
        self.assertIn("Job: idle", report)
        self.assertIn("succeeded", report)
        self.assertIn("mise: Update check timed out for npm:a@1", report)
        self.assertIn("mise: Update check failed for npm:b@2", report)
        self.assertEqual(report.count("npm:a@1"), 1)
        self.assertNotIn("minimum_release_age", report)
        self.assertNotIn("warn", report.lower())

    def test_skips_by_reason(self):
        messages = [
            "=== start ===",
            "skip chatgpt: auto_updates app updates itself",
            "skip android-commandlinetools: artifact type artifact needs manual review",
            "skip wechat: auto_updates app updates itself",
            "=== done ===",
        ]
        lines = [f"2026-01-01 04:00:00 {m}" for m in messages]
        report = summary("state = not running", Path("missing.plist"), lines)
        self.assertLess(report.index("Manual review"), report.index("App handles"))
        self.assertIn("App handles its own updates: chatgpt, wechat", report)
        self.assertIn("Manual review required for Homebrew `artifact`: android-commandlinetools", report)

    def test_failed_pass_and_raw_run(self):
        with tempfile.TemporaryDirectory() as home:
            paths = Paths(Path(home))
            paths.plist.parent.mkdir(parents=True, exist_ok=True)
            paths.plist.write_bytes(plistlib.dumps({"StartCalendarInterval": {"Hour": 6, "Minute": 5}}))
            paths.log_file.parent.mkdir(parents=True, exist_ok=True)
            messages = ["=== start ===", "--- update exit=1", "skip foo: pinned by the user", "=== done ==="]
            lines = [f"2026-01-01 06:05:00 {message}" for message in messages]
            lines[1:1] = [f"2026-01-01 06:05:00     output {i}" for i in range(30)]
            paths.log_file.with_name(paths.log_file.name + ".1").write_text(
                "old\n" + "\n".join(lines[:12]) + "\n",
                encoding="utf-8",
            )
            paths.log_file.write_text("\n".join(lines[12:]), encoding="utf-8")
            self._check_modes(home, lines)

    def _check_modes(self, home: str, lines: list[str]) -> None:
        for flags in ([], ["--verbose"]):
            report = self._status(home, *flags)
            self.assertIn("failed", report)
            self.assertIn("06:05 (", report)
            self.assertIn("Version pinned by user: foo", report)
            self.assertNotIn("\nold\n", report)
            if flags:
                self.assertTrue(report.endswith("\n".join(lines) + "\n"))
            else:
                self.assertNotIn("output 0", report)

    def _status(self, home: str, *flags: str) -> str:
        return self._cli(home, "status", *flags, exit_code=0)

    def _cli(self, home: str, *args: str, exit_code: int) -> str:
        previous = os.environ.copy()
        output = io.StringIO()
        try:
            os.environ.update(HOME=home, COLUMNS="100")
            with contextlib.redirect_stdout(output):
                self.assertEqual(cli.main(list(args)), exit_code)
        finally:
            os.environ.clear()
            os.environ.update(previous)
        return output.getvalue()

    def test_latest_timing_and_timeout(self):
        lines = [
            "2026-01-01 00:00:00 === start ===",
            "2026-01-01 00:01:00 --- old exit=1",
            "2026-01-01 00:02:00 === done ===",
            "2026-01-02 00:00:00 === start ===",
            "2026-01-02 00:00:01 --- brew update: secret",
            "2026-01-02 00:00:03 --- brew update exit=0",
            "2026-01-02 00:00:04 --- post-upgrade command: private",
            "2026-01-02 00:00:05 another run holds the lock; exiting",
            "2026-01-02 00:00:11 --- post-upgrade command timed out after 7s; killing process group",
            "2026-01-02 00:00:12 --- post-upgrade command exit=124",
            "2026-01-02 00:00:13 === done ===",
        ]
        report = summary("", Path("missing"), lines)
        self.assertIn("13s total", report)
        self.assertIn("Slowest step: post-upgrade command (8s)", report)
        self.assertEqual(report.count("timed out"), 1)
        for hidden in ("exit=124", "secret", "private", "old exit"):
            self.assertNotIn(hidden, report)

    def test_lock_contention_does_not_split_the_owner_run(self):
        start = "2026-01-01 00:00:00 === start ==="
        busy = "2026-01-01 00:00:01 another run holds the lock; exiting"
        done = "2026-01-01 00:00:05 === done ==="
        self.assertIn("5s total", summary("", Path("missing"), [start, busy, done]))
        self.assertIn("failed", summary("", Path("missing"), [start, done, busy]))
        self.assertIn("incomplete", summary("", Path("missing"), [start, done, start]))

    def test_legacy_lock_contender_preserves_the_owner_failure(self):
        lines = [
            "2026-01-01 00:00:00 === start ===",
            "2026-01-01 00:00:01 --- brew update: brew update",
            "2026-01-01 00:00:02 --- brew update exit=1",
            "2026-01-01 00:00:03 === start ===",
            "2026-01-01 00:00:04 another run holds the lock; exiting",
            "2026-01-01 00:00:05 === done ===",
        ]
        with tempfile.TemporaryDirectory() as home:
            paths = Paths(Path(home))
            paths.log_dir.mkdir(parents=True)
            paths.log_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
            report = self._status(home)
            self.assertIn("2026-01-01 00:00:00 — failed (5s total)", report)
            self.assertIn("brew update exit=1", report)
            self.assertNotIn("succeeded", report)
            self.assertTrue(self._status(home, "--verbose").endswith("\n".join(lines) + "\n"))

    def test_current_lock_contender_keeps_a_new_run_after_an_interrupted_pass(self):
        report = _report(
            "=== start ===",
            "--- brew update: brew update",
            "--- brew update exit=1",
            "=== start ===",
            "--- brew update: brew update",
            "--- brew update exit=0",
            "another run holds the lock; exiting",
            "=== done ===",
        )
        self.assertIn("succeeded", report)
        self.assertNotIn("brew update exit=1", report)

    def test_actual_upgrades_and_versions(self):
        messages = [
            "=== start ===",
            "--- brew upgrade formulae: brew upgrade --formula",
            "    ==> Upgrading 3 outdated packages:",
            "    planned 1 -> 2",
            "    ==> Upgrading foo@1",
            "      1.0 -> 1.1",
            "    \U0001f37a  /opt/homebrew/Cellar/foo@1/1.1: 15 files, 4.1MB",
            "    ==> Upgrading no-emoji 3 -> 4",
            "    /opt/homebrew/Cellar/no-emoji/4: 1 file, 4KB",
            "    ==> Upgrading failedpkg 2 -> 3",
            "    Error: cannot write /opt/homebrew/Cellar/failedpkg/3",
            "    🍺  /opt/homebrew/Cellar/failedpkg/2: 15 files, 4KB",
            "--- brew upgrade formulae exit=1",
            "--- post-upgrade command: private",
            "    ==> Upgrading unrelated",
            "--- post-upgrade command exit=0",
            "--- brew upgrade casks: brew upgrade --cask app not-selected",
            "    ==> Upgrading app 4 -> 5",
            "--- brew upgrade casks exit=0",
            "--- brew upgrade casks: brew upgrade --cask another-app",
            "    ==> Upgrading another-app 2 -> 3",
            "    🍺  another-app was successfully upgraded.",
            "    ==> Upgrading broken-app 1 -> 2",
            "    Error: broken-app was successfully installed! is not a valid path",
            "--- brew upgrade casks exit=1",
            "=== done ===",
        ]
        lines = [f"2026-02-01 00:00:00 {msg}" for msg in messages]
        report = summary("", Path("missing"), lines)
        self.assertIn("Upgraded (Homebrew formulae): foo@1, no-emoji", report)
        self.assertIn("Upgraded (Homebrew casks): app, another-app", report)
        for hidden in ("planned", "failedpkg", "unrelated", "not-selected", "1.0", "private", "broken-app"):
            self.assertNotIn(hidden, report)
        detail = summary("", Path("missing"), lines, verbose=True)
        self.assertIn("foo@1 (1.0 -> 1.1)", detail)
        self.assertIn("app (4 -> 5)", detail)

    def test_partial_brew_upgrades_use_the_final_homebrew_sections(self):
        messages = [
            "=== start ===",
            "--- brew upgrade formulae: brew upgrade --formula -y",
            "    ==> Upgrading 3 outdated packages:",
            "    failed-formula  1 -> 2",
            "    baz             1 -> 2",
            "    unlinked        4",
            "    Error: failed-formula could not be upgraded",
            "    ==> Upgraded 2 outdated packages",
            "    baz       1  -> 2",
            "    unlinked  4",
            "    ==> 1 Pinned formula",
            "    pinned 1",
            "--- brew upgrade formulae exit=1",
            "--- brew upgrade casks: brew upgrade --cask -y -- gh-app broken-app",
            "    ==> Upgrading gh-app",
            "      2.93.0 -> 2.95.0",
            "    Error: broken-app could not be upgraded",
            "    ==> Upgraded 1 requested outdated package",
            "    gh-app 2.93.0 -> 2.95.0",
            "--- brew upgrade casks exit=1",
            "=== done ===",
        ]
        report = _report(*messages)
        self.assertIn("failed", report)
        self.assertIn("Upgraded (Homebrew formulae): baz, unlinked", report)
        self.assertIn("Upgraded (Homebrew casks): gh-app", report)
        detail = _report(*messages, verbose=True)
        self.assertIn("Upgraded (Homebrew formulae): baz (1 -> 2), unlinked (4)", detail)
        self.assertIn("Upgraded (Homebrew casks): gh-app (2.93.0 -> 2.95.0)", detail)
        for omitted in ("failed-formula", "broken-app", "pinned"):
            self.assertNotIn(omitted, detail)

    def test_mise_upgrade_lists_only_the_completed_upgrade_block(self):
        messages = [
            "=== start ===",
            "--- post-upgrade command: /opt/homebrew/bin/mise upgrade --yes",
            "    Upgraded 2 tools:",
            "      rust 1.100.1 → 1.101.0",
            "    mise WARN  Error getting latest version for npm:typescript@6: timed out after 20.00s",
            "    backend progress on stderr",
            "      npm:@scope/tool 2.0 → 2.1",
            "      stray 1 → 2",
            "    mise Newer versions are available but do not match the configured version ranges:",
            "      node 24 → 26 (~/.config/mise/config.toml)",
            "    mise WARN  Could not check 1 tool for updates: npm:typescript@6",
            "--- post-upgrade command exit=0",
            "skip chatgpt: auto_updates app updates itself",
            "=== done ===",
        ]
        report = _report(*messages)
        self.assertIn("Upgraded: rust, npm:@scope/tool", report)
        self.assertLess(report.index("Upgraded:"), report.index("Skipped casks:"))
        self.assertEqual(report.count("Update check timed out"), 1)
        self.assertEqual(report.count("npm:typescript@6"), 1)
        self.assertNotIn("Update check failed", report)
        self.assertNotIn("1.100.1", report)
        detail = _report(*messages, verbose=True)
        self.assertIn("rust (1.100.1 → 1.101.0)", detail)
        self.assertIn("npm:@scope/tool (2.0 → 2.1)", detail)
        self.assertNotIn("stray", detail)
        self.assertNotIn("node", detail)

    def test_mise_upgrade_requires_the_step_its_header_and_successful_exit(self):
        report = _report(
            "=== start ===",
            "--- post-upgrade command: mise upgrade --bump",
            "    Upgraded 1 tool:",
            "      bumped 1 → 2",
            "--- post-upgrade command exit=0",
            "--- post-upgrade command: other upgrade",
            "    Upgraded 1 tool:",
            "      unrelated 1 → 2",
            "    mise WARN  Error getting latest version for fake: timed out after 20.00s",
            "--- post-upgrade command exit=0",
            "--- post-upgrade command: mise upgrade --yes",
            "    mise Newer versions are available but do not match the configured version ranges:",
            "      suggested 1 → 2",
            "--- post-upgrade command exit=0",
            "--- post-upgrade command: mise upgrade --yes",
            "    Upgraded 1 tool:",
            "      failed 1 → 2",
            "--- post-upgrade command exit=1",
            "--- post-upgrade command: mise upgrade --yes",
            "    Upgraded 1 tool:",
            "      unfinished 1 → 2",
        )
        self.assertNotIn("Upgraded:", report)
        self.assertNotIn("fake", report)
        self.assertIn("exit=1", report)

    def test_timeout_phase_uses_only_the_timed_out_steps_known_output(self):
        phase = "    mise checking tracked configs       resolving tracked configs"
        timeout = "--- post-upgrade command timed out after 7s; killing process group"
        for output in ([phase, timeout], [timeout, phase]):
            with self.subTest(output=output):
                report = _report(
                    "=== start ===",
                    "--- post-upgrade command: mise upgrade --yes",
                    *output,
                    "    stderr contains a private path /private/config.toml",
                    "--- post-upgrade command exit=124",
                    "--- post-upgrade command: unrelated",
                    phase,
                    timeout,
                    "--- post-upgrade command exit=124",
                    "=== done ===",
                )
                self.assertEqual(report.count("Last known phase: mise checking tracked configs"), 1)
                self.assertEqual(report.count(timeout), 2)
                self.assertNotIn("exit=124", report)
                self.assertNotIn("/private/config.toml", report)

    def test_done_preserves_runner_error_and_uses_control_timestamps(self):
        diagnostic = (
            "error: cannot list outdated casks: "
            "/private/brew info --cask --json=v2 --installed: exited 23: TOKEN=secret"
        )
        lines = [
            "2026-01-01 04:00:00 === start ===",
            "2026-01-01 04:00:01 --- brew update: brew update",
            "2026-01-01 04:00:02     2030-02-08 09:10:11 error: child diagnostic",
            "2026-01-01 04:00:03 --- brew update exit=0",
            f"2026-01-01 04:00:04 {diagnostic}",
            "2026-01-01 04:00:05 === done ===",
        ]
        with tempfile.TemporaryDirectory() as home:
            paths = Paths(Path(home))
            paths.log_dir.mkdir(parents=True)
            paths.log_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
            report = self._status(home)
            self.assertIn("2026-01-01 04:00:00 — failed (5s total)", report)
            self.assertIn("Slowest step: brew update (2s)", report)
            self.assertIn("cannot list outdated casks (exited 23)", report)
            for hidden in ("/private/", "--json=v2", "TOKEN=secret", "child diagnostic"):
                self.assertNotIn(hidden, report)
            self.assertTrue(self._status(home, "--verbose").endswith("\n".join(lines) + "\n"))

    def test_legacy_cask_diagnostic_is_only_shown_in_verbose_mode(self):
        diagnostic = "cannot list outdated casks: brew outdated timed out"
        messages = ["=== start ===", f"error: {diagnostic}", "=== done ==="]
        report = _report(*messages)
        self.assertIn("failed", report)
        self.assertIn("cannot list outdated casks", report)
        self.assertNotIn("brew outdated timed out", report)
        self.assertIn(diagnostic, _report(*messages, verbose=True))

    def test_setup_error_hides_invalid_configuration_details(self):
        with tempfile.TemporaryDirectory() as home:
            paths = Paths(Path(home))
            paths.config.parent.mkdir(parents=True)
            paths.config.write_text('{"post_upgrade_commands": [["TOKEN=secret", 3]]}', encoding="utf-8")
            self._cli(home, "run", exit_code=1)
            report = self._status(home)
            self.assertIn("failed", report)
            self.assertIn("could not load configuration", report)
            self.assertNotIn("TOKEN=secret", report)
            self.assertNotIn("post_upgrade_commands", report)
            self.assertIn("TOKEN=secret", self._status(home, "--verbose"))

    def test_log_rotated_twice_has_no_complete_result(self):
        with tempfile.TemporaryDirectory() as home:
            paths = Paths(Path(home))
            log = Logger(paths.log_file)
            log.write("=== start ===")
            for _ in range(2):
                log.write("    " + "x" * LOG_MAX_BYTES)
            log.write("--- brew update exit=0")
            log.write("=== done ===")
            rotated = log.path.with_name(log.path.name + ".1")
            lines = (rotated.read_text(encoding="utf-8") + log.path.read_text(encoding="utf-8")).splitlines()
            self.assertFalse(any("=== start ===" in line for line in lines))
            self.assertTrue(lines[-1].endswith("=== done ==="))
            report = summary("", paths.plist, lines)
            self.assertIn("incomplete (missing start)", report)
            self.assertNotIn("succeeded", report)
            self.assertNotIn("total", report)

    def test_status_retries_when_log_rotates_between_reads(self):
        current = None
        reads = 0

        # The audit event lets the test rotate real files at the reader's open boundary.
        def rotate_before_current_read(event: str, args: tuple[str, str | None, int]) -> None:
            nonlocal reads
            if current is None or event != "open" or args[0] != str(current) or args[2] & os.O_ACCMODE:
                return
            reads += 1
            if reads == 1 or rotation == "always":
                current.replace(rotated)
                current.write_text("2026-01-02 00:00:02     upgrade in progress\n", encoding="utf-8")

        sys.addaudithook(rotate_before_current_read)
        for rotation in ("once", "always"):
            with self.subTest(rotation=rotation), tempfile.TemporaryDirectory() as home:
                paths = Paths(Path(home))
                current = paths.log_file
                rotated = current.with_suffix(".log.1")
                paths.log_dir.mkdir(parents=True)
                rotated.write_text(
                    "2026-01-01 00:00:00 === start ===\n2026-01-01 00:00:01 === done ===\n", encoding="utf-8"
                )
                current.write_text(
                    "2026-01-02 00:00:00 === start ===\n2026-01-02 00:00:01 --- brew update exit=13\n", encoding="utf-8"
                )
                reads = 0
                try:
                    report = self._status(home, "--verbose")
                finally:
                    current = None
                self.assertNotIn("2026-01-01", report)
                if rotation == "once":
                    self.assertIn("Last run: 2026-01-02 00:00:00 — failed", report)
                    self.assertIn("brew update exit=13", report)
                    self.assertIn("upgrade in progress", report)
                    self.assertEqual(reads, 2)
                else:
                    self.assertIn("Last run: unknown", report)
                    self.assertEqual(reads, 3)
                    self.assertNotIn("upgrade in progress", report)

    def test_status_skips_symlinks_in_both_log_slots(self):
        with tempfile.TemporaryDirectory() as home:
            paths = Paths(Path(home))
            paths.log_dir.mkdir(parents=True)
            private = Path(home) / "private.log"
            private.write_text("2026-01-01 00:00:00 error: TOKEN=secret\n", encoding="utf-8")
            paths.log_file.symlink_to(private)
            paths.log_file.with_suffix(".log.1").symlink_to(private)
            for flags in ([], ["--verbose"]):
                report = self._status(home, *flags)
                self.assertIn("Last run: unknown", report)
                self.assertNotIn("TOKEN=secret", report)

    def test_summary_wraps_to_terminal_width(self):
        names = [f"skip package-{i}: requires review" for i in range(25)]
        lines = [f"2026-01-01 00:00:00 {item}" for item in ["=== start ===", *names, "=== done ==="]]
        previous = os.environ.get("COLUMNS")
        try:
            os.environ["COLUMNS"] = "42"
            report = summary("", Path("missing"), lines)
        finally:
            if previous is None:
                del os.environ["COLUMNS"]
            else:
                os.environ["COLUMNS"] = previous
        self.assertLessEqual(max(map(len, report.splitlines())), 42)
        self.assertIn("package-24", report)

    def test_long_durations_identify_the_slowest_command(self):
        lines = [
            "2026-01-01 04:00:00+0800 === start ===",
            "2026-01-01 04:00:10+0800 --- post-upgrade command: mise upgrade --yes",
            "2026-01-01 05:05:18+0800 --- post-upgrade command exit=0",
            "2026-01-01 05:05:20+0800 === done ===",
        ]
        report = summary("", Path("missing"), lines)
        self.assertIn("1h 05m 20s total", report)
        self.assertIn("Slowest step: mise upgrade (1h 05m 08s)", report)

    def test_locked_start_recovers_after_interruption_before_first_step(self):
        lines = [
            "2026-01-01 04:00:00+0800 === start ===",
            "2026-01-02 04:00:00+0800 === start ===",
            "2026-01-02 04:00:01+0800 --- brew update: brew update",
            "2026-01-02 04:00:04+0800 --- brew update exit=0",
            "2026-01-02 04:00:05+0800 === done ===",
        ]
        report = summary("", Path("missing"), lines)
        self.assertIn("2026-01-02 04:00:00+08:00 — succeeded (5s total)", report)

    def test_waiting_legacy_start_does_not_take_the_owners_done(self):
        lines = [
            "2026-01-01 00:00:00 === start ===",
            "2026-01-01 00:00:01 --- brew update: brew update",
            "2026-01-01 00:00:02 --- brew update exit=13",
            "2026-01-01 00:00:03 === start ===",
            "2026-01-01 00:00:05 === done ===",
        ]
        denied = "2026-01-01 00:00:06 another run holds the lock; exiting"
        next_update = "2026-01-01 00:00:06 --- brew update: brew update"
        finish = ["2026-01-01 00:00:08 --- brew update exit=0", "2026-01-01 00:00:10 === done ==="]
        for tail in ([], [denied]):
            with self.subTest(tail=tail):
                report = summary("", Path("missing"), lines + tail)
                self.assertIn("00:00:00 — failed (5s total)", report)
                self.assertIn("brew update exit=13", report)
        report = summary("", Path("missing"), [*lines, next_update])
        self.assertIn("00:00:03 — incomplete", report)
        self.assertNotIn("total", report)
        report = summary("", Path("missing"), [*lines, next_update, *finish])
        self.assertIn("00:00:03 — succeeded (7s total)", report)
        self.assertNotIn("exit=13", report)

    def test_legacy_overlapping_starts_without_an_identifiable_owner_are_incomplete(self):
        lock = "another run holds the lock; exiting"
        update = "--- brew update: brew update"
        for events in ((lock, update), (update, lock), (update,)):
            with self.subTest(events=events):
                report = _report("=== start ===", "=== start ===", *events, "--- brew update exit=0", "=== done ===")
                self.assertIn("incomplete", report)
                self.assertNotIn("succeeded", report)
                self.assertNotIn("total", report)

    def test_parallel_config_failure_does_not_close_the_owner(self):
        with tempfile.TemporaryDirectory() as home:
            path = Paths(Path(home)).config
            path.parent.mkdir(parents=True)
            for data in (
                "{",
                "[]",
                '{"post_upgrade_commands": {}}',
                '{"post_upgrade_commands": [3]}',
                '{"post_upgrade_commands": [["TOKEN=secret", 3]]}',
            ):
                with self.subTest(data=data):
                    path.write_text(data, encoding="utf-8")
                    with self.assertRaises(config.ConfigError) as caught:
                        config.load(path)
                    for prefix in ("error: ", "error: could not load configuration: "):
                        self._check_parallel_config_error(prefix + str(caught.exception))

    def _check_parallel_config_error(self, error: str) -> None:
        messages = ["=== start ===", "--- brew update: brew update", error]
        standalone = _report(*messages)
        self.assertIn("failed", standalone)
        self.assertIn("Warning: could not load configuration", standalone)
        self.assertNotIn("config.json", standalone)
        self.assertNotIn("TOKEN=secret", standalone)
        owner = _report(*messages, "--- brew update exit=0", "=== done ===", verbose=True)
        self.assertIn("succeeded", owner)
        self.assertIn("Slowest step: brew update", owner)
        self.assertNotIn("Warning:", owner)

    def test_skip_target_paths_only_appear_in_verbose_mode(self):
        messages = [
            "=== start ===",
            "skip app: app target ~/Private Folder/Private.app is outside Applications",
            "skip bin: binary target /private/bin/tool is outside the Homebrew bin directory",
            "skip legacy: app target /private/linebreak",
            "skip malformed: app target is not a .app bundle",
            (
                "skip wrapper: installed receipt: command wrapper target /private/receipt/wrapper"
                " is outside the Homebrew bin directory"
            ),
            "=== done ===",
        ]
        report = _report(*messages)
        detail = _report(*messages, verbose=True)
        self.assertIn("app target is outside Applications: app, legacy", report)
        self.assertIn("app target is not a .app bundle: malformed", report)
        self.assertNotIn("/private/linebreak", report)
        self.assertIn("/private/linebreak", detail)
        self.assertIn("binary target is outside the Homebrew bin directory: bin", report)
        self.assertIn("installed receipt: command wrapper target is outside the Homebrew bin directory", report)
        for path in ("~/Private Folder/Private.app", "/private/bin/tool", "/private/receipt/wrapper"):
            self.assertNotIn(path, report)
            self.assertIn(path, detail)

    def test_custom_homebrew_badges_and_shared_names_preserve_each_upgrade(self):
        messages = [
            "=== start ===",
            "--- brew upgrade formulae: brew upgrade --formula",
            "    ==> Upgrading shared 1 -> 2",
            "    custom badge 🛠  /opt/homebrew/Cellar/shared/2: 2 files, 8KB",
            "--- brew upgrade formulae exit=1",
            "--- brew upgrade casks: brew upgrade --cask shared",
            "    ==> Upgrading shared 3 -> 4",
            "    custom badge 🛠  shared was successfully upgraded.",
            "--- brew upgrade casks exit=1",
            "--- post-upgrade command: mise upgrade -y",
            "    Upgraded 1 tool:",
            "      shared 5 → 6",
            "--- post-upgrade command exit=0",
            "=== done ===",
        ]
        detail = _report(*messages, verbose=True)
        report = _report(*messages)
        for source, version in (("Homebrew formulae", "1 -> 2"), ("Homebrew casks", "3 -> 4"), ("mise", "5 → 6")):
            with self.subTest(source=source):
                self.assertIn(f"Upgraded ({source}): shared\n", report + "\n")
                self.assertIn(f"Upgraded ({source}): shared ({version})", detail)

    def test_mise_short_and_combined_bump_flags_are_excluded(self):
        for flags in ("-b", "-yb", "-by", "-l"):
            with self.subTest(flags=flags):
                report = _report(
                    "=== start ===",
                    f"--- post-upgrade command: mise upgrade {flags}",
                    "    Upgraded 1 tool:",
                    "      bumped 1 → 2",
                    "--- post-upgrade command exit=0",
                    "=== done ===",
                )
                self.assertIn("succeeded", report)
                self.assertNotIn("bumped", report)

    def test_schedule_requires_integer_hour_and_minute(self):
        with tempfile.TemporaryDirectory() as directory:
            plist = Path(directory) / "job.plist"
            for hour, minute in ((True, 5), (6, False), (6.0, 5), (6, 5.0), ("6", 5), (24, 5), (6, -1)):
                with self.subTest(hour=hour, minute=minute):
                    plist.write_bytes(plistlib.dumps({"StartCalendarInterval": {"Hour": hour, "Minute": minute}}))
                    self.assertIn("Schedule: unknown", summary("", plist, []))
            plist.write_bytes(plistlib.dumps({"StartCalendarInterval": {"Hour": 6, "Minute": 5}}))
            self.assertIn("Schedule: daily at 06:05", summary("", plist, []))

    def test_timing_across_an_offset_change(self):
        lines = [
            "2026-11-01 01:59:57-0400 === start ===",
            "2026-11-01 01:59:58-0400 --- brew update: brew update",
            "2026-11-01 01:00:01-0500 --- brew update exit=0",
            "2026-11-01 01:00:02-0500 === done ===",
        ]
        report = summary("", Path("missing"), lines)
        self.assertIn("01:59:57-04:00 — succeeded (5s total)", report)
        self.assertIn("Slowest step: brew update (3s)", report)
        lines[0] = lines[0].replace("-0400", "")
        report = summary("", Path("missing"), lines)
        self.assertIn("succeeded", report)
        self.assertNotIn("total", report)
        self.assertIn("Slowest step: brew update (3s)", report)

    def test_legacy_timing_across_clock_changes(self):
        previous = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "America/New_York"
            time.tzset()
            spring = ["2026-03-08 01:59:59 === start ===", "2026-03-08 03:00:04 === done ==="]
            fall = ["2026-11-01 01:10:00 === start ===", "2026-11-01 01:10:05 === done ==="]
            self.assertIn("5s total", summary("", Path("missing"), spring))
            self.assertNotIn("total", summary("", Path("missing"), fall))
        finally:
            if previous is None:
                del os.environ["TZ"]
            else:
                os.environ["TZ"] = previous
            time.tzset()

    def test_empty_skipped_and_legacy(self):
        def report(*messages: str) -> str:
            run = ["=== start ===", *messages, "=== done ==="]
            return summary("", Path("missing"), [f"2026-01-01 04:00:00 {line}" for line in run])

        self.assertIn("No outdated casks", report("no outdated casks"))
        legacy = "no outdated cask passed the safety gate"
        self.assertIn("legacy log", report(legacy))
        skipped = report("skip aaa: auto_updates app updates itself", "skip bbb: download has no checksum", legacy)
        self.assertIn("All outdated casks skipped", skipped)
        self.assertLess(skipped.index("bbb"), skipped.index("aaa"))
