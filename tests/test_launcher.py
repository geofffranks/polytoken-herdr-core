# pattern: Imperative Shell tests
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from polytoken_herdr.launcher import launch_command, launch_selection, run

MISSING_CONFIG = "/nonexistent/polytoken-herdr/launch.json"


def write_config(directory, document, mode=0o600):
    import json
    directory = Path(os.path.realpath(directory))
    path = directory / "launch.json"
    if document is not None:
        path.write_text(json.dumps(document))
        os.chmod(path, mode)
    return str(path)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        isolated = patch.dict(os.environ, {"POLYTOKEN_HERDR_LAUNCH_CONFIG": MISSING_CONFIG})
        isolated.start()
        self.addCleanup(isolated.stop)
    def test_launch_preserves_public_commands_without_requiring_hooks(self):
        with tempfile.TemporaryDirectory() as root:
            command = launch_command("worker", root, None, "local", "a; $(false)")
            self.assertEqual(command[:3], ["hc", "run", "--bg"])
            self.assertIn("--global", command)
            self.assertEqual(command[-1], "a; $(false)")
            config = Path(root) / "custom-config"
            config.mkdir()
            self.assertIn(str(config.resolve()), launch_command("worker", root, config, None, None))

    def test_standalone_runs_without_changing_environment_or_registry(self):
        with patch.dict(os.environ, {"PATH": "/bin", "HERDR_ENV": "original"}, clear=True), \
             patch("polytoken_herdr.launcher.wait_for_tui", return_value=7) as wait, \
             patch("polytoken_herdr.launcher.tempfile.mkdtemp") as temporary:
            self.assertEqual(run(None, "model", "hello"), 7)
            temporary.assert_not_called()
            self.assertEqual(wait.call_args.args[0], ["polytoken", "new", "--model", "model", "--prompt", "hello"])
            self.assertEqual(wait.call_args.args[1], dict(os.environ))

    def test_managed_run_binds_reporter_and_cleans_only_its_private_registry(self):
        with tempfile.TemporaryDirectory() as root, \
             patch.dict(os.environ, {"HC_TERMINAL_ID": "t99"}, clear=True), \
             patch("polytoken_herdr.launcher.tempfile.mkdtemp", return_value=root), \
             patch("polytoken_herdr.launcher.terminal_output"), \
             patch("polytoken_herdr.launcher.run_proxy", return_value=0) as wait, \
             patch("polytoken_herdr.launcher.cleanup_registry") as cleanup:
            self.assertEqual(run(None, None, None), 0)
            command, env, output = wait.call_args.args
            self.assertEqual(command, ["polytoken", "new", "--sessions-dir", root + "/sessions"])
            self.assertEqual(env["HERDR_ENV"], "1")
            self.assertEqual(cleanup.call_args.args[0], Path(root))

    def test_explicit_registry_is_not_reaped_or_deleted(self):
        with patch.dict(os.environ, {"HC_TERMINAL_ID": "t99"}, clear=True), \
             patch("polytoken_herdr.launcher.terminal_output"), \
             patch("polytoken_herdr.launcher.run_proxy", return_value=0) as wait, \
             patch("polytoken_herdr.launcher.cleanup_registry") as cleanup:
            run(None, None, None, "abc", "/caller-owned/sessions")
            self.assertIn("/caller-owned/sessions", wait.call_args.args[0])
            cleanup.assert_not_called()

    def test_resume_uses_native_history_registry_and_never_reaps_it(self):
        with patch.dict(os.environ, {"HC_TERMINAL_ID": "t99", "HOME": "/home/operator"}, clear=True), \
             patch("polytoken_herdr.launcher.terminal_output"), \
             patch("polytoken_herdr.launcher.run_proxy", return_value=0) as wait, \
             patch("polytoken_herdr.launcher.cleanup_registry") as cleanup:
            run(None, None, None, "abc")
            self.assertEqual(wait.call_args.args[0], ["polytoken", "continue", "--", "abc"])
            cleanup.assert_not_called()

    def test_configured_native_mode_omits_the_cli_registry_and_records_the_derived_root(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(os.path.realpath(Path(root) / "home"))
            home.mkdir()
            config = write_config(home, {"storage": {"mode": "native"}})
            derived = str(home / ".local" / "share" / "polytoken" / "sessions")
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9", "HOME": str(home),
                                         "POLYTOKEN_HERDR_LAUNCH_CONFIG": config}), \
                 patch("polytoken_herdr.launcher.tempfile.mkdtemp") as temporary, \
                 patch("polytoken_herdr.launcher.terminal_output"), \
                 patch("polytoken_herdr.launcher.run_proxy", return_value=0) as wait, \
                 patch("polytoken_herdr.launcher.cleanup_registry") as cleanup:
                self.assertEqual(run(None, None, None), 0)
                self.assertEqual(wait.call_args.args[0], ["polytoken", "new"])
                self.assertEqual(wait.call_args.args[1]["POLYTOKEN_HERDR_SESSIONS_DIR"], derived)
                temporary.assert_not_called()
                cleanup.assert_not_called()

    def test_configured_explicit_registry_is_forwarded_and_never_reaped(self):
        with tempfile.TemporaryDirectory() as root:
            registry = str(Path(root) / "caller" / "sessions")
            config = write_config(root, {"storage": {"mode": "explicit", "sessions_dir": registry}})
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9", "HOME": str(root),
                                         "POLYTOKEN_HERDR_LAUNCH_CONFIG": config}), \
                 patch("polytoken_herdr.launcher.tempfile.mkdtemp") as temporary, \
                 patch("polytoken_herdr.launcher.terminal_output"), \
                 patch("polytoken_herdr.launcher.run_proxy", return_value=0) as wait, \
                 patch("polytoken_herdr.launcher.cleanup_registry") as cleanup:
                self.assertEqual(run(None, None, None), 0)
                self.assertIn(registry, wait.call_args.args[0])
                temporary.assert_not_called()
                cleanup.assert_not_called()

    def test_cli_sessions_dir_overrides_the_configured_mode(self):
        with tempfile.TemporaryDirectory() as root:
            config = write_config(root, {"storage": {"mode": "native"}})
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9", "HOME": str(root),
                                         "POLYTOKEN_HERDR_LAUNCH_CONFIG": config}), \
                 patch("polytoken_herdr.launcher.terminal_output"), \
                 patch("polytoken_herdr.launcher.run_proxy", return_value=0) as wait, \
                 patch("polytoken_herdr.launcher.cleanup_registry") as cleanup:
                run(None, None, None, None, "/caller/sessions")
                self.assertIn("/caller/sessions", wait.call_args.args[0])
                cleanup.assert_not_called()

    def test_launch_environment_literals_and_files_reach_polytoken(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(os.path.realpath(Path(root) / "home"))
            (home / "private").mkdir(parents=True)
            dotenv = home / "private" / "bridge.env"
            dotenv.write_text("FILE_ONLY=from-file\n")
            os.chmod(dotenv, 0o600)
            os.chmod(home / "private", 0o700)
            config = write_config(home, {
                "storage": {"mode": "native"},
                "environment": {"POLYTOKEN_BRIDGE_ENABLE": "1"},
                "environment_files": ["~/private/bridge.env"]})
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9", "HOME": str(home),
                                         "INHERITED_MARK": "kept",
                                         "POLYTOKEN_HERDR_LAUNCH_CONFIG": config}), \
                 patch("polytoken_herdr.launcher.terminal_output"), \
                 patch("polytoken_herdr.launcher.run_proxy", return_value=0) as wait, \
                 patch("polytoken_herdr.launcher.cleanup_registry"):
                run(None, None, None)
                env = wait.call_args.args[1]
        self.assertEqual(env["POLYTOKEN_BRIDGE_ENABLE"], "1")
        self.assertEqual(env["FILE_ONLY"], "from-file")
        self.assertEqual(env["INHERITED_MARK"], "kept")
        self.assertEqual(env["HERDR_ENV"], "1")

    def test_native_root_mismatch_is_rejected_before_creating_a_registry(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(os.path.realpath(Path(root) / "home"))
            home.mkdir()
            config = write_config(home, {
                "storage": {"mode": "native"},
                "environment": {"XDG_DATA_HOME": str(home / "elsewhere")}})
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9", "HOME": str(home),
                                         "POLYTOKEN_HERDR_LAUNCH_CONFIG": config}), \
                 patch("polytoken_herdr.launcher.tempfile.mkdtemp") as temporary, \
                 patch("polytoken_herdr.launcher.run_proxy") as wait:
                with self.assertRaises(ValueError) as caught:
                    run(None, None, None)
                self.assertNotIn(str(home), str(caught.exception))
                temporary.assert_not_called()
                wait.assert_not_called()

    def test_launch_flags_forward_storage_selection_without_values(self):
        command = launch_command("worker", "/project", None, None, None,
                                 "explicit", "/registry/sessions")
        self.assertIn("--storage", command)
        self.assertEqual(command[command.index("--storage") + 1], "explicit")
        self.assertEqual(command[command.index("--sessions-dir") + 1], "/registry/sessions")
        self.assertNotIn("POLYTOKEN_BRIDGE_ENABLE", command)

    def test_launch_selection_resolves_and_validates_before_the_terminal_exists(self):
        with tempfile.TemporaryDirectory() as root:
            config = write_config(root, {"storage": {"mode": "native"}})
            with patch.dict(os.environ, {"HOME": str(root),
                                         "POLYTOKEN_HERDR_LAUNCH_CONFIG": config}):
                self.assertEqual(launch_selection(None, None), ("native", None))
                with self.assertRaises(ValueError):
                    launch_selection(None, "explicit")

    def test_launch_child_flags_reproduce_the_direct_run_selection(self):
        """Composition: what launch forwards, the child run must reproduce."""
        with tempfile.TemporaryDirectory() as root:
            home = Path(os.path.realpath(Path(root) / "home"))
            home.mkdir()
            config = write_config(home, {"storage": {"mode": "native"}})
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9", "HOME": str(home),
                                         "POLYTOKEN_HERDR_LAUNCH_CONFIG": config}):
                mode, directory = launch_selection(None, None)
                child_flags = launch_command("worker", ".", None, None, None, mode, directory)
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9", "HOME": str(home),
                                         "POLYTOKEN_HERDR_LAUNCH_CONFIG": config}), \
                 patch("polytoken_herdr.launcher.terminal_output"), \
                 patch("polytoken_herdr.launcher.run_proxy", return_value=0) as wait, \
                 patch("polytoken_herdr.launcher.cleanup_registry") as cleanup:
                run(None, None, None)
                direct = (wait.call_args.args[0], dict(wait.call_args.args[1]))
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9", "HOME": str(home),
                                         "POLYTOKEN_HERDR_LAUNCH_CONFIG": config}), \
                 patch("polytoken_herdr.launcher.terminal_output"), \
                 patch("polytoken_herdr.launcher.run_proxy", return_value=0) as wait, \
                 patch("polytoken_herdr.launcher.cleanup_registry") as cleanup:
                # The child receives the forwarded flags as its own CLI arguments.
                arguments = {"storage": None, "sessions": None}
                iterator = iter(child_flags[child_flags.index("run", 6) + 1:])
                for flag, value in zip(iterator, iterator):
                    if flag == "--storage":
                        arguments["storage"] = value
                    elif flag == "--sessions-dir":
                        arguments["sessions"] = value
                run(None, None, None, None, arguments["sessions"], arguments["storage"])
                via_launch = (wait.call_args.args[0], dict(wait.call_args.args[1]))
        self.assertEqual(direct[0], via_launch[0])
        self.assertEqual(direct[1]["POLYTOKEN_HERDR_SESSIONS_DIR"],
                         via_launch[1]["POLYTOKEN_HERDR_SESSIONS_DIR"])
        cleanup.assert_not_called()
