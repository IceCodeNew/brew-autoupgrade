"""Acceptance scenarios for the pass runner, using real commands on a temp home."""

import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brew_autoupgrade.brew import _full_token_name, brew_env
from brew_autoupgrade.cask_gate import Selection, Skipped
from brew_autoupgrade.config import Config
from brew_autoupgrade.paths import Paths
from brew_autoupgrade.runner import (
    Logger,
    Step,
    brew_steps,
    cask_step,
    exclusive_lock,
    run_once,
    run_steps,
)

FAKE_BREW = """\
#!/bin/sh
# Records every call on stderr so JSON output on stdout stays parseable.
printf 'called: brew %s\\n' "$*" >&2
case "$1" in
  info) cat "$FAKE_BREW_CASKS" ;;
  tap-info) cat "$FAKE_BREW_TAPS" ;;
  --caskroom) printf '/opt/homebrew/Caskroom\\n' ;;
  update) [ -z "${FAKE_BREW_FAIL_UPDATE:-}" ] || exit 1 ;;
esac
"""


class CaskStep(unittest.TestCase):
    def test_cask_step_names_only_allowed_casks(self):
        step = cask_step(Path("/opt/homebrew/bin/brew"), Selection(("hiddenbar", "akuity"), ()))
        self.assertEqual(
            step.argv,
            (
                "/opt/homebrew/bin/brew",
                "upgrade",
                "--cask",
                "-y",
                "--no-quit",
                "--require-sha",
                "--skip-cask-deps",
                "--",
                "hiddenbar",
                "akuity",
            ),
        )

    def test_no_allowed_casks_means_no_step(self):
        selection = Selection((), (Skipped("firefox", "auto_updates app updates itself"),))
        self.assertIsNone(cask_step(Path("/opt/homebrew/bin/brew"), selection))


class BrewSteps(unittest.TestCase):
    def test_brew_steps_are_update_formulae_then_configured_commands(self):
        config = Config(post_upgrade_commands=(("mise", "upgrade", "--yes"),))
        steps = brew_steps(Path("/opt/homebrew/bin/brew"), config)
        self.assertEqual(
            [step.argv for step in steps],
            [
                ("/opt/homebrew/bin/brew", "update"),
                ("/opt/homebrew/bin/brew", "upgrade", "--formula", "-y"),
                ("mise", "upgrade", "--yes"),
            ],
        )

    def test_default_config_runs_no_extra_commands(self):
        steps = brew_steps(Path("/opt/homebrew/bin/brew"), Config())
        self.assertEqual(len(steps), 2)


class RunSteps(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.logger = Logger(self.root / "run.log")

    def tearDown(self):
        self.tmp.cleanup()

    def test_failing_step_does_not_stop_the_next_one(self):
        env = dict(os.environ)
        steps = [
            Step("fails", ("/bin/sh", "-c", "echo boom >&2; exit 3"), 30),
            Step("runs", ("/bin/sh", "-c", "echo second"), 30),
        ]
        failures = run_steps(self.logger, steps, env)
        self.assertEqual(failures, 1)
        log = self.logger.path.read_text(encoding="utf-8")
        self.assertIn("boom", log)
        self.assertIn("second", log)
        self.assertIn("--- fails exit=3", log)
        self.assertIn("--- runs exit=0", log)

    def test_child_sees_both_streams_in_log_before_exit(self):
        script = """
import pathlib, sys, time
log = pathlib.Path(sys.argv[1])
print('first', flush=True)
print('second', file=sys.stderr, flush=True)
for _ in range(200):
    if any(line[25:] == '    second' for line in log.read_text(encoding='utf-8').splitlines()):
        break
    time.sleep(0.01)
else:
    sys.exit(2)
print('=== done ===')
print('--- fake exit=3')
"""
        step = Step("live", (sys.executable, "-c", script, str(self.logger.path)), 10)
        self.assertEqual(run_steps(self.logger, [step], dict(os.environ)), 0)
        lines = self.logger.path.read_text(encoding="utf-8").splitlines()
        expected = ["    first", "    second", "    === done ===", "    --- fake exit=3"]
        self.assertEqual([line[25:] for line in lines[1:-1]], expected)

    def test_log_write_failure_does_not_kill_the_active_step(self):
        script = """
import pathlib, sys, time
log = pathlib.Path(sys.argv[1])
log.rename(log.with_suffix('.saved'))
log.symlink_to(log.with_suffix('.saved'))
print('log write fails now', flush=True)
for _ in range(5):
    print('keep draining output', flush=True)
    time.sleep(0.1)
log.with_suffix('.finished').touch()
"""
        step = Step("live", (sys.executable, "-c", script, str(self.logger.path)), 10)
        try:
            with self.assertRaisesRegex(RuntimeError, "could not log live.*code 0"):
                run_steps(self.logger, [step], dict(os.environ))
        finally:
            self.assertTrue(self.logger.path.with_suffix(".finished").exists())
        self.assertNotIn("log write fails now\n", self.logger.path.read_text(encoding="utf-8"))

    def test_timeout_preserves_partial_output(self):
        script = "import time; print('partial', end='', flush=True); time.sleep(10)"
        step = Step("partial", (sys.executable, "-c", script), 1)
        self.assertEqual(run_steps(self.logger, [step], dict(os.environ)), 1)
        self.assertIn("    partial\n", self.logger.path.read_text(encoding="utf-8"))

    def test_timeout_is_reported_and_counted_as_failure(self):
        env = dict(os.environ)
        steps = [Step("slow", ("/bin/sleep", "5"), 1)]
        self.assertEqual(run_steps(self.logger, steps, env), 1)
        self.assertIn("timed out after 1s", self.logger.path.read_text(encoding="utf-8"))

    def test_timeout_kills_the_step_and_its_children_without_waiting(self):
        env = dict(os.environ)
        marker = self.root / "child.pid"
        script = f"/bin/sleep 30 & echo $! > {marker}; /bin/sleep 30"
        step = Step("spawns", ("/bin/sh", "-c", script), 1)
        started = time.monotonic()
        self.assertEqual(run_steps(self.logger, [step], env), 1)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 10, "a timed-out step must not wait for its children")
        child = int(marker.read_text(encoding="utf-8").strip())
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)

    def test_stdin_is_closed_so_a_prompting_command_does_not_wait(self):
        env = dict(os.environ)
        steps = [Step("reads", ("/bin/sh", "-c", "read line || echo eof"), 30)]
        self.assertEqual(run_steps(self.logger, steps, env), 0)
        self.assertIn("eof", self.logger.path.read_text(encoding="utf-8"))

    def test_escaped_child_holding_the_pipe_does_not_hang_the_run(self):
        env = dict(os.environ)
        # The python child leaves the process group and keeps stdout open, so
        # the killpg cannot reach it and the pipes stay held.
        script = (
            '/usr/bin/python3 -c "import os, time; os.setsid(); time.sleep(60)" & '
            "/bin/sleep 60"
        )
        step = Step("escaped", ("/bin/sh", "-c", script), 1)
        started = time.monotonic()
        with mock.patch("brew_autoupgrade.runner.KILL_GRACE_SECONDS", 2):
            self.assertEqual(run_steps(self.logger, [step], env), 1)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 20, "a step whose child escaped must still return")
        self.assertIn("pipes still held after kill", self.logger.path.read_text(encoding="utf-8"))

    def test_non_utf8_output_is_replaced_instead_of_aborting_the_pass(self):
        # brew prints build logs and caveats that are not always valid UTF-8.
        env = dict(os.environ)
        steps = [
            Step("noisy", ("/bin/sh", "-c", r"printf 'caf\377 latte\n' >&2; exit 0"), 30),
            Step("after", ("/bin/sh", "-c", "echo still ran"), 30),
        ]
        self.assertEqual(run_steps(self.logger, steps, env), 0)
        log = self.logger.path.read_text(encoding="utf-8")
        self.assertIn("--- noisy exit=0", log)
        self.assertIn("still ran", log)

    def test_timeout_after_the_group_already_exited_still_finishes_the_step(self):
        # The group can exit between the timeout and the killpg call.
        env = dict(os.environ)
        steps = [Step("slow", ("/bin/sleep", "5"), 1)]
        with mock.patch("brew_autoupgrade.runner.os.killpg", side_effect=ProcessLookupError):
            self.assertEqual(run_steps(self.logger, steps, env), 1)
        self.assertIn("--- slow exit=124", self.logger.path.read_text(encoding="utf-8"))


class LoggerPermissions(unittest.TestCase):
    def test_log_is_created_and_kept_at_mode_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            logger = Logger(Path(tmp) / "logs" / "run.log")
            logger.write("first")
            self.assertEqual(stat.S_IMODE(logger.path.stat().st_mode), 0o600)
            # A log left wider by an earlier version is tightened on the next write.
            logger.path.chmod(0o644)
            logger.write("second")
            self.assertEqual(stat.S_IMODE(logger.path.stat().st_mode), 0o600)

    def test_log_does_not_follow_a_symlink(self):
        with tempfile.TemporaryDirectory() as home:
            target = Path(home) / "unrelated"
            target.write_text("unchanged", encoding="utf-8")
            logger = Logger(Path(home) / "log")
            logger.path.symlink_to(target)
            with self.assertRaises(OSError):
                logger.write("sensitive")
            self.assertEqual(target.read_text(encoding="utf-8"), "unchanged")

    def test_log_larger_than_the_limit_is_rotated_to_one_previous_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            logger = Logger(Path(tmp) / "logs" / "run.log")
            logger.write("first")
            with mock.patch("brew_autoupgrade.runner.LOG_MAX_BYTES", 1):
                logger.write("second")
            rotated = logger.path.with_name(logger.path.name + ".1")
            self.assertTrue(rotated.is_file())
            self.assertIn("first", rotated.read_text(encoding="utf-8"))
            self.assertIn("second", logger.path.read_text(encoding="utf-8"))
            # A second rotation replaces the previous copy instead of adding more.
            with mock.patch("brew_autoupgrade.runner.LOG_MAX_BYTES", 1):
                logger.write("third")
            self.assertEqual(sorted(p.name for p in logger.path.parent.iterdir()), ["run.log", "run.log.1"])
            self.assertIn("second", rotated.read_text(encoding="utf-8"))


class StepStartFailure(unittest.TestCase):
    def test_missing_executable_is_logged_as_exit_127(self):
        with tempfile.TemporaryDirectory() as tmp:
            logger = Logger(Path(tmp) / "run.log")
            steps = [Step("missing", ("/nonexistent/binary",), 30)]
            self.assertEqual(run_steps(logger, steps, dict(os.environ)), 1)
            log = logger.path.read_text(encoding="utf-8")
            self.assertIn("--- missing exit=127", log)


class TokenName(unittest.TestCase):
    def test_qualified_old_token_is_reduced_like_brew_does(self):
        # brew takes the third field of split("/", 3), keeping the rest.
        self.assertEqual(_full_token_name("hiddenbar"), "hiddenbar")
        self.assertEqual(_full_token_name("homebrew/cask/hiddenbar"), "hiddenbar")
        self.assertEqual(_full_token_name("a/b/c/d"), "c/d")
        self.assertEqual(_full_token_name("a/b"), "a/b")


class BrewEnv(unittest.TestCase):
    def test_brew_directory_leads_path_and_sudo_is_disabled(self):
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
            env = brew_env(Path("/opt/homebrew/bin/brew"))
        self.assertEqual(env["PATH"].split(os.pathsep)[0], "/opt/homebrew/bin")
        self.assertEqual(env["HOMEBREW_NO_SUDO"], "1")

    def test_missing_path_still_yields_the_system_directories(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            env = brew_env(Path("/opt/homebrew/bin/brew"))
        self.assertTrue(env["PATH"].startswith("/opt/homebrew/bin" + os.pathsep))
        self.assertIn("/usr/bin", env["PATH"])


class ExclusiveLock(unittest.TestCase):
    def test_second_run_gives_up_while_the_first_holds_the_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "run.lock"
            with exclusive_lock(lock) as first:
                self.assertTrue(first)
                with exclusive_lock(lock) as second:
                    self.assertFalse(second)
            with exclusive_lock(lock) as third:
                self.assertTrue(third)


class RunOnce(unittest.TestCase):
    """Drive run_once against a fake brew that answers the three queries it makes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.paths = Paths(self.home)
        self.logger = Logger(self.paths.log_file)

        self.casks_file = self.home / "casks.json"
        self.taps_file = self.home / "taps.json"
        self.casks_file.write_text(
            '{"casks":['
            '{"token":"hiddenbar","tap":"homebrew/cask","outdated":true,"pinned":false,'
            '"sha256":"aa","url":"https://e.test/a.dmg","version":"1.0",'
            '"artifacts":[{"app":["HiddenBar.app"],"target":"/Applications/HiddenBar.app"}]},'
            '{"token":"firefox","tap":"homebrew/cask","outdated":true,"pinned":false,"auto_updates":true,'
            '"sha256":"bb","url":"https://e.test/b.dmg","version":"1.0",'
            '"artifacts":[{"app":["Firefox.app"],"target":"/Applications/Firefox.app"}]}]}',
            encoding="utf-8",
        )
        self.taps_file.write_text('[{"name":"homebrew/cask","official":true}]', encoding="utf-8")

        self.brew = self.home / "bin" / "brew"
        self.brew.parent.mkdir(parents=True, exist_ok=True)
        self.brew.write_text(FAKE_BREW, encoding="utf-8")
        self.brew.chmod(self.brew.stat().st_mode | stat.S_IXUSR)

        self.env = mock.patch.dict(
            os.environ,
            {
                "PATH": f"{self.brew.parent}:/usr/bin:/bin",
                "FAKE_BREW_CASKS": str(self.casks_file),
                "FAKE_BREW_TAPS": str(self.taps_file),
            },
        )
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_pass_upgrades_only_the_cask_the_gate_allows(self):
        code = run_once(self.paths, Config(post_upgrade_commands=(("/usr/bin/true",),)), self.logger)
        self.assertEqual(code, 0)
        log = self.paths.log_file.read_text(encoding="utf-8")
        self.assertIn("skip firefox: auto_updates app updates itself", log)
        self.assertIn(
            "brew upgrade --cask -y --no-quit --require-sha --skip-cask-deps -- hiddenbar",
            log,
        )
        self.assertNotIn("firefox", log.split("--- brew upgrade casks")[1])

    def test_failing_brew_update_still_runs_later_steps_and_returns_nonzero(self):
        os.environ["FAKE_BREW_FAIL_UPDATE"] = "1"
        code = run_once(self.paths, Config(), self.logger)
        self.assertEqual(code, 1)
        log = self.paths.log_file.read_text(encoding="utf-8")
        self.assertIn("--- brew update exit=1", log)
        self.assertIn("--- brew upgrade formulae exit=0", log)
        self.assertIn("=== done ===", log)

    def test_unreadable_cask_list_is_reported_and_returns_nonzero(self):
        self.casks_file.write_text("not json", encoding="utf-8")
        code = run_once(self.paths, Config(), self.logger)
        self.assertEqual(code, 1)
        self.assertIn("cannot list outdated casks", self.paths.log_file.read_text(encoding="utf-8"))

    def test_missing_brew_exits_nonzero_and_logs(self):
        with (
            mock.patch.dict(os.environ, {"PATH": "/nonexistent"}),
            mock.patch("brew_autoupgrade.brew.BREW_DIRS", ()),
        ):
            code = run_once(self.paths, Config(), self.logger)
        self.assertEqual(code, 1)
        self.assertIn("brew executable not found", self.paths.log_file.read_text(encoding="utf-8"))

    def test_no_outdated_casks_are_logged_separately(self):
        self.casks_file.write_text('{"casks": []}', encoding="utf-8")
        self.assertEqual(run_once(self.paths, Config(), self.logger), 0)
        log = self.paths.log_file.read_text(encoding="utf-8")
        self.assertIn("no outdated casks", log)
        self.assertNotIn("passed the safety gate", log)
        self.assertNotIn("--- brew upgrade casks:", log)

    def test_second_pass_fails_while_the_first_holds_the_lock(self):
        with exclusive_lock(self.paths.lock_file) as acquired:
            self.assertTrue(acquired)
            code = run_once(self.paths, Config(), self.logger)
        self.assertEqual(code, 1)
        self.assertIn("another run holds the lock", self.paths.log_file.read_text(encoding="utf-8"))
        self.assertNotIn("=== start ===", self.paths.log_file.read_text(encoding="utf-8"))

    def _install(
        self,
        caskroom: Path,
        installed_as: str = "hiddenbar",
        receipt: object = None,
        caskfile: object = ("json", "{}"),
    ) -> None:
        """Lay out an installed cask the way brew writes it.

        brew picks the newest timestamp directory and the first of json,
        internal.json, rb that exists, so the caskfile matters as much as the
        receipt.
        """
        root = caskroom / installed_as / ".metadata"
        stamp = root / "1.0" / "20260101000000.0" / "Casks"
        stamp.mkdir(parents=True, exist_ok=True)
        if caskfile is not None:
            suffix, text = caskfile
            (stamp / f"{installed_as}.{suffix}").write_text(text, encoding="utf-8")
        if receipt is not None:
            (root / "INSTALL_RECEIPT.json").write_text(json.dumps(receipt), encoding="utf-8")

    def test_installed_receipt_with_a_dangerous_uninstall_skips_the_cask(self):
        caskroom = self.home / "Caskroom"
        self._install(
            caskroom,
            receipt={"uninstall_artifacts": [{"uninstall": [{"pkgutil": "com.example.pkg"}]}]},
        )
        with mock.patch("brew_autoupgrade.brew.caskroom", return_value=str(caskroom)):
            code = run_once(self.paths, Config(), self.logger)
        self.assertEqual(code, 0)
        log = self.paths.log_file.read_text(encoding="utf-8")
        self.assertIn("skip hiddenbar: installed receipt: uninstall uses pkgutil", log)
        self.assertIn("no outdated cask passed the safety gate", log)

    def test_missing_receipt_does_not_skip_a_cask_the_definition_allows(self):
        caskroom = self.home / "Caskroom"
        with mock.patch("brew_autoupgrade.brew.caskroom", return_value=str(caskroom)):
            code = run_once(self.paths, Config(), self.logger)
        self.assertEqual(code, 0)
        self.assertIn(
            "brew upgrade --cask -y --no-quit --require-sha --skip-cask-deps -- hiddenbar",
            self.paths.log_file.read_text(encoding="utf-8"),
        )

    def test_receipt_with_flight_blocks_skips_the_cask(self):
        # brew keeps a Ruby caskfile for such a cask and evaluates it on upgrade.
        caskroom = self.home / "Caskroom"
        self._install(caskroom, receipt={"uninstall_flight_blocks": True})
        with mock.patch("brew_autoupgrade.brew.caskroom", return_value=str(caskroom)):
            code = run_once(self.paths, Config(), self.logger)
        self.assertEqual(code, 0)
        log = self.paths.log_file.read_text(encoding="utf-8")
        self.assertIn("skip hiddenbar: installed receipt cannot be read", log)

    def test_ruby_caskfile_skips_the_cask(self):
        caskroom = self.home / "Caskroom"
        self._install(caskroom, receipt={"uninstall_artifacts": []}, caskfile=("rb", "cask 'hiddenbar'"))
        with mock.patch("brew_autoupgrade.brew.caskroom", return_value=str(caskroom)):
            code = run_once(self.paths, Config(), self.logger)
        self.assertEqual(code, 0)
        self.assertIn(
            "skip hiddenbar: installed receipt cannot be read",
            self.paths.log_file.read_text(encoding="utf-8"),
        )

    def test_json_caskfile_carrying_artifacts_skips_the_cask(self):
        # brew prefers a caskfile's own artifacts over the receipt's.
        caskroom = self.home / "Caskroom"
        self._install(
            caskroom,
            receipt={"uninstall_artifacts": []},
            caskfile=("json", json.dumps({"artifacts": [{"uninstall": [{"delete": "/etc/hosts"}]}]})),
        )
        with mock.patch("brew_autoupgrade.brew.caskroom", return_value=str(caskroom)):
            code = run_once(self.paths, Config(), self.logger)
        self.assertEqual(code, 0)
        self.assertIn(
            "skip hiddenbar: installed receipt cannot be read",
            self.paths.log_file.read_text(encoding="utf-8"),
        )

    def test_receipt_under_an_old_token_is_still_checked(self):
        # A renamed cask keeps its receipt under the previous token.
        caskroom = self.home / "Caskroom"
        self._install(
            caskroom,
            installed_as="oldname",
            receipt={"uninstall_artifacts": [{"uninstall": [{"pkgutil": "com.example.pkg"}]}]},
        )
        self.casks_file.write_text(
            '{"casks":[{"token":"hiddenbar","old_tokens":["oldname"],"tap":"homebrew/cask",'
            '"outdated":true,"pinned":false,"sha256":"aa","url":"https://e.test/a.dmg","version":"1.0",'
            '"artifacts":[{"app":["HiddenBar.app"],"target":"/Applications/HiddenBar.app"}]}]}',
            encoding="utf-8",
        )
        with mock.patch("brew_autoupgrade.brew.caskroom", return_value=str(caskroom)):
            code = run_once(self.paths, Config(), self.logger)
        self.assertEqual(code, 0)
        self.assertIn(
            "skip hiddenbar: installed receipt: uninstall uses pkgutil",
            self.paths.log_file.read_text(encoding="utf-8"),
        )

    def test_dot_prefixed_version_directory_is_ignored_like_brew_does(self):
        # brew's Pathname.glob skips dot-prefixed names at every level, so a
        # dot version directory must not be the one the gate reads.
        caskroom = self.home / "Caskroom"
        self._install(
            caskroom,
            receipt={"uninstall_artifacts": []},
            caskfile=("json", "{}"),
        )
        dot = caskroom / "hiddenbar" / ".metadata" / ".1.0" / "99999999999999.0" / "Casks"
        dot.mkdir(parents=True, exist_ok=True)
        (dot / "hiddenbar.rb").write_text("cask 'hiddenbar'", encoding="utf-8")
        with mock.patch("brew_autoupgrade.brew.caskroom", return_value=str(caskroom)):
            code = run_once(self.paths, Config(), self.logger)
        self.assertEqual(code, 0)
        self.assertIn(
            "brew upgrade --cask -y --no-quit --require-sha --skip-cask-deps -- hiddenbar",
            self.paths.log_file.read_text(encoding="utf-8"),
        )


if __name__ == "__main__":
    unittest.main()
