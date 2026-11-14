# pattern: Imperative Shell tests
import sys
import unittest
from unittest.mock import patch
from polytoken_herdr import cli


class CliTests(unittest.TestCase):
    def test_sessions_directory_both_forms_and_continue_remain_separate_operands(self):
        for options in (["--sessions-dir", "/path with spaces"], ["--sessions-dir=/path with spaces"]):
            with self.subTest(options=options), \
                 patch.object(sys, "argv", ["polytoken-herdr", "run", "--global", *options,
                                            "--continue", "valid-id"]), \
                 patch.object(cli, "run", return_value=0) as run:
                self.assertEqual(cli.main(), 0)
                run.assert_called_once_with(None, None, None, "valid-id", "/path with spaces", None, None, None)

    def test_obsolete_hook_command_is_silent_and_succeeds(self):
        import subprocess
        from pathlib import Path
        entry = Path(cli.__file__).with_name("entry.py")
        for extra in ([], ["--unknown", "operand"]):
            with self.subTest(extra=extra):
                result = subprocess.run([sys.executable, str(entry), "hook", *extra],
                                        input=b'{"prompt_id": "p"}', capture_output=True)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))

    def test_restore_passes_only_validated_labels_to_launcher(self):
        with patch.object(sys, "argv", ["polytoken-herdr", "restore"]), \
             patch.object(cli, "restore_labels", return_value=("abc", "/sessions")), \
             patch.object(cli, "run", return_value=0) as run:
            self.assertEqual(cli.main(), 0)
            run.assert_called_once_with(None, None, None, "abc", "/sessions")

    def test_invalid_resume_is_rejected_before_starting_a_child(self):
        from polytoken_herdr.launcher import run
        with patch("polytoken_herdr.launcher.tempfile.mkdtemp") as temporary, \
             patch("polytoken_herdr.launcher.wait_for_tui") as wait:
            with self.assertRaises(ValueError):
                run(None, None, None, "-bad")
            wait.assert_not_called()
            temporary.assert_not_called()

    def test_run_forwards_storage_selection(self):
        with patch.object(sys, "argv", ["polytoken-herdr", "run", "--global",
                                        "--storage", "native"]), \
             patch.object(cli, "run", return_value=0) as run:
            self.assertEqual(cli.main(), 0)
            run.assert_called_once_with(None, None, None, None, None, "native", None, None)

    def test_run_opt_in_forwards_owned_session_cleanup_flag(self):
        with patch.object(sys, "argv", ["polytoken-herdr", "run", "--global",
                                        "--reap-owned-on-exit"]), \
             patch.object(cli, "run", return_value=0) as run:
            self.assertEqual(cli.main(), 0)
            run.assert_called_once_with(None, None, None, None, None, None, None, None,
                                        reap_owned_on_exit=True)

    def test_start_opt_in_forwards_owned_session_cleanup_flag(self):
        with patch.object(sys, "argv", ["polytoken-herdr", "start", "--global",
                                        "--reap-owned-on-exit"]), \
             patch.object(cli, "start_terminal", return_value={"terminal": "t1", "session": None,
                                                                  "created": True}) as start:
            self.assertEqual(cli.main(), 0)
            self.assertTrue(start.call_args.kwargs["reap_owned_on_exit"])

    def test_launch_validates_storage_before_spawning_and_forwards_the_selection(self):
        with patch.object(sys, "argv", ["polytoken-herdr", "launch", "--global",
                                        "--name", "worker", "--storage", "native"]), \
             patch.object(cli, "launch_selection", return_value=("native", None)) as selection, \
             patch.object(cli.subprocess, "call", return_value=0) as call:
            self.assertEqual(cli.main(), 0)
            selection.assert_called_once_with(None, "native", launch_config=None)
            command = call.call_args.args[0]
        self.assertIn("--storage", command)
        self.assertEqual(command[command.index("--storage") + 1], "native")

    def test_launch_config_failure_creates_no_terminal(self):
        with patch.object(sys, "argv", ["polytoken-herdr", "launch", "--global",
                                        "--name", "worker"]), \
             patch.object(cli, "launch_selection", side_effect=ValueError("bad configuration")), \
             patch.object(cli.subprocess, "call") as call:
            self.assertEqual(cli.main(), 1)
            call.assert_not_called()
