# pattern: Imperative Shell tests
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from polytoken_herdr import cli

CLAUDE_WRAPPER = Path.home() / ".local" / "lib" / "claude-herdr" / "bin" / "claude"
CLAUDE_PARSE_ERROR = ("claude: unsupported or invalid launch arguments; "
                      "use --help (native CLI: polytoken)\n")
DISCORD_ENV = Path.home() / ".config" / "polytoken-discord.env"


class CliTests(unittest.TestCase):
    def test_sessions_directory_both_forms_and_continue_remain_separate_operands(self):
        for options in (["--sessions-dir", "/path with spaces"], ["--sessions-dir=/path with spaces"]):
            with self.subTest(options=options), \
                 patch.object(sys, "argv", ["polytoken-herdr", "run", "--global", *options,
                                            "--continue", "valid-id"]), \
                 patch.object(cli, "run", return_value=0) as run:
                self.assertEqual(cli.main(), 0)
                run.assert_called_once_with(None, None, None, "valid-id", "/path with spaces", None, None, None)

    def test_restore_delegates_to_the_launcher_restore(self):
        with patch.object(sys, "argv", ["polytoken-herdr", "restore"]), \
             patch.object(cli, "restore", return_value=0) as restore:
            self.assertEqual(cli.main(), 0)
            restore.assert_called_once_with()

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


class ClaudeWrapperContractTests(unittest.TestCase):
    """Pin the exact claude wrapper surface the Discord bridge launches.

    The wrapper lives outside this repository; these tests skip when it is
    not installed. They only read it and its documented configuration shape,
    never execute a launch, and they never print credential values.
    """

    @classmethod
    def setUpClass(cls):
        if not CLAUDE_WRAPPER.is_file():
            raise unittest.SkipTest(f"the claude wrapper is not installed at {CLAUDE_WRAPPER}")
        loader = importlib.machinery.SourceFileLoader("claude_herdr_wrapper", str(CLAUDE_WRAPPER))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        cls.wrapper = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.wrapper)

    def assert_parse_error(self, argv):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), \
             self.assertRaises(SystemExit) as raised:
            self.wrapper.arguments(argv)
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(stderr.getvalue(), CLAUDE_PARSE_ERROR)

    def test_arguments_default_to_a_plain_new_session(self):
        args = self.wrapper.arguments([])
        self.assertIsNone(args.session)
        self.assertEqual(args.command, "new")
        self.assertEqual(args.cwd, os.getcwd())

    def test_arguments_accept_one_exact_session_with_a_working_directory(self):
        args = self.wrapper.arguments(["--working-dir", "/tmp", "--config-dir", "/cfg",
                                       "--sessions-dir", "/reg", "continue", "abc-1"])
        self.assertEqual((args.command, args.session, args.cwd, args.config_dir,
                          args.sessions_dir), ("continue", "abc-1", "/tmp", "/cfg", "/reg"))

    def test_arguments_reject_ambiguous_or_malformed_launch_argv(self):
        for argv in (
            ["new", "abc"],                      # new never takes a session
            ["attach"],                          # attach requires one exact session
            ["continue", "bad/id"],              # session IDs are restricted
            ["attach", "abc def"],
            ["attach", "abc", "--model", "m"],   # launch-only options on attach
            ["attach", "abc", "--prompt", "p"],
            ["attach", "abc", "--facet", "f"],
            ["--cwd", ""],                       # empty paths are ambiguous
            ["--config-dir", ""],
            ["--sessions-dir", ""],
            ["bogus"],                           # unsupported subcommand
            ["--sess", "/reg", "new"],           # abbreviations are disabled
        ):
            with self.subTest(argv=argv):
                self.assert_parse_error(argv)

    def written_settings(self, root, document, adapter_mode=0o755, launch_exists=True):
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        adapter = root / "adapter"
        adapter.write_text("#!/bin/sh\nexit 0\n")
        os.chmod(adapter, adapter_mode)
        launch = root / "launch.json"
        if launch_exists:
            launch.write_text("{}\n")
        path = root / "claude.json"
        path.write_text(json.dumps(document))
        return path

    def test_settings_accept_exactly_adapter_and_launch_config_paths(self):
        with tempfile.TemporaryDirectory() as root:
            path = self.written_settings(root, {"adapter": str(Path(root) / "adapter"),
                                                "launch_config": str(Path(root) / "launch.json")})
            settings = self.wrapper.settings(str(path))
        self.assertEqual(set(settings), {"adapter", "launch_config"})

    def test_settings_reject_invalid_documents(self):
        adapter = "/bin/adapter-must-exist"
        launch = "/tmp/launch-must-exist"
        cases = {
            "not an object": [],
            "extra key": {"adapter": adapter, "launch_config": launch, "extra": "x"},
            "missing launch_config": {"adapter": adapter},
            "missing adapter": {"launch_config": launch},
            "relative adapter": {"adapter": "relative/adapter", "launch_config": launch},
            "relative launch_config": {"adapter": adapter, "launch_config": "relative/launch"},
            "nul path": {"adapter": "a\0b", "launch_config": launch},
            "non-string path": {"adapter": 3, "launch_config": launch},
        }
        for name, document in cases.items():
            with self.subTest(case=name), tempfile.TemporaryDirectory() as root:
                path = self.written_settings(root, document)
                with self.assertRaises(ValueError):
                    self.wrapper.settings(str(path))

    def test_settings_require_an_executable_adapter_and_a_real_launch_config(self):
        with tempfile.TemporaryDirectory() as outer:
            for name, document, adapter_mode, launch_exists in (
                ("adapter missing", {"adapter": str(Path(outer) / "gone"),
                                     "launch_config": str(Path(outer) / "launch.json")},
                 0o755, True),
                ("adapter not executable", {"adapter": str(Path(outer) / "adapter"),
                                            "launch_config": str(Path(outer) / "launch.json")},
                 0o644, True),
                ("launch config missing", {"adapter": str(Path(outer) / "adapter"),
                                           "launch_config": str(Path(outer) / "gone.json")},
                 0o755, False),
            ):
                with self.subTest(case=name), \
                     self.assertRaises(ValueError) as raised:
                    self.wrapper.settings(str(self.written_settings(
                        Path(outer) / name.replace(" ", "-"), document,
                        adapter_mode=adapter_mode, launch_exists=launch_exists)))
                self.assertIn(str(raised.exception), {
                    "configured adapter is not executable",
                    "configured launch environment is missing"})

    def test_command_builds_the_exact_native_retained_adapter_argv(self):
        config = {"adapter": "/bin/adapter", "launch_config": "/lc/launch.json"}
        new_global = self.wrapper.command(self.wrapper.arguments(
            ["--model", "m", "--prompt", "hello world", "--facet", "f"]), config)
        self.assertEqual(new_global,
                         ["/bin/adapter", "run", "--global", "--launch-config", "/lc/launch.json",
                          "--storage", "native", "--reap-owned-on-exit",
                          "--model", "m", "--prompt", "hello world", "--facet", "f"])
        with_config = self.wrapper.command(self.wrapper.arguments(
            ["--config-dir", "/cfg", "new"]), config)
        self.assertEqual(with_config, ["/bin/adapter", "run", "--config", "/cfg",
                                       "--launch-config", "/lc/launch.json",
                                       "--storage", "native", "--reap-owned-on-exit"])
        pinned = self.wrapper.command(self.wrapper.arguments(
            ["--sessions-dir", "/reg", "continue", "abc-1"]), config)
        self.assertEqual(pinned, ["/bin/adapter", "run", "--global", "--launch-config",
                                  "/lc/launch.json", "--storage", "native",
                                  "--reap-owned-on-exit", "--sessions-dir", "/reg",
                                  "--continue", "abc-1"])

    def test_wrapper_argv_is_accepted_by_the_adapter_cli_for_new_sessions(self):
        launch_argv = self.wrapper.command(
            self.wrapper.arguments(["--model", "m1", "--prompt", "hello world"]),
            {"adapter": "/bin/adapter", "launch_config": "/lc/launch.json"})
        with patch.object(sys, "argv", ["polytoken-herdr", *launch_argv[1:]]), \
             patch.object(cli, "run", return_value=0) as run:
            self.assertEqual(cli.main(), 0)
        run.assert_called_once_with(None, "m1", "hello world", None, None,
                                    "native", "/lc/launch.json", None,
                                    reap_owned_on_exit=True)

    def test_wrapper_argv_is_accepted_by_the_adapter_cli_for_continues(self):
        launch_argv = self.wrapper.command(
            self.wrapper.arguments(["--sessions-dir", "/reg", "continue", "abc-1"]),
            {"adapter": "/bin/adapter", "launch_config": "/lc/launch.json"})
        with patch.object(sys, "argv", ["polytoken-herdr", *launch_argv[1:]]), \
             patch.object(cli, "run", return_value=0) as run:
            self.assertEqual(cli.main(), 0)
        run.assert_called_once_with(None, None, None, "abc-1", "/reg",
                                    "native", "/lc/launch.json", None,
                                    reap_owned_on_exit=True)

    def test_wrapper_rejects_invalid_argv_without_touching_configuration(self):
        """Subprocess level: the exact error surface, before any side effect."""
        result = subprocess.run([sys.executable, str(CLAUDE_WRAPPER), "new", "oops"],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stderr, CLAUDE_PARSE_ERROR)
        self.assertEqual(result.stdout, "")


class DiscordBridgeEnvironmentTests(unittest.TestCase):
    def test_discord_bridge_env_file_is_owner_only_key_value_pairs(self):
        if not DISCORD_ENV.is_file() or not os.access(DISCORD_ENV, os.R_OK):
            self.skipTest(f"the Discord bridge environment is not readable at {DISCORD_ENV}")
        self.assertEqual(DISCORD_ENV.stat().st_mode & 0o077, 0,
                         "the Discord bridge environment must stay owner-only")
        keys = []
        for line in DISCORD_ENV.read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            # Only the key shape is asserted; values stay out of test output.
            self.assertRegex(line, r"^[A-Za-z_][A-Za-z0-9_]*=")
            keys.append(line.split("=", 1)[0])
        self.assertTrue(keys, "the readable Discord environment declares bridge variables")


if __name__ == "__main__":
    unittest.main()
