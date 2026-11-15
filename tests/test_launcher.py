# pattern: Imperative Shell tests
import os
from pathlib import Path
import tempfile
import threading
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

    def test_owned_shutdown_uses_captured_credential_and_checks_health(self):
        import io
        import json
        from unittest.mock import MagicMock
        from polytoken_herdr import launcher
        with tempfile.TemporaryDirectory() as root:
            credential = Path(root) / "credential.json"
            credential.write_text(json.dumps({"token": "original-token"}))
            owned = launcher.capture_owned_daemon({"pid": 123, "port": 4567,
                                                   "credential_file_path": str(credential)}, "owned-id")
            credential.write_text(json.dumps({"token": "replacement-token"}))
            health = io.BytesIO(b'{"session_id":"owned-id","pid":123}')
            shutdown = MagicMock(status=200)
            opener = MagicMock()
            opener.open.side_effect = [health, shutdown]
            with patch.object(launcher, "build_opener", return_value=opener):
                launcher.reap_owned_session(owned)
            requests = [call.args[0] for call in opener.open.call_args_list]
            self.assertEqual([r.full_url for r in requests], ["http://127.0.0.1:4567/health", "http://127.0.0.1:4567/terminate"])
            self.assertEqual(requests[1].get_header("Authorization"), "Bearer original-token")
            self.assertEqual(requests[1].get_method(), "POST")

    def test_owned_shutdown_refuses_replacement_daemon(self):
        import io
        from unittest.mock import MagicMock
        from polytoken_herdr import launcher
        opener = MagicMock()
        opener.open.return_value = io.BytesIO(b'{"session_id":"owned-id","pid":456}')
        with patch.object(launcher, "build_opener", return_value=opener):
            launcher.reap_owned_session(("owned-id", 123, 4567, "original-token"))
        self.assertEqual(opener.open.call_count, 1)

    def test_managed_run_passes_facet_and_marks_its_terminal(self):
        with tempfile.TemporaryDirectory() as root, \
             patch.dict(os.environ, {"HC_TERMINAL_ID": "t99", "HOME": root}, clear=True), \
             patch("polytoken_herdr.launcher.tempfile.mkdtemp", return_value=root), \
             patch("polytoken_herdr.launcher.terminal_output"), \
             patch("polytoken_herdr.launcher.run_proxy", return_value=0) as wait, \
             patch("polytoken_herdr.launcher.cleanup_registry") as cleanup, \
             patch("polytoken_herdr.launcher.mark_terminal") as labels:
            self.assertEqual(run(None, None, None, facet="plan"), 0)
            command, env, output = wait.call_args.args
            self.assertEqual(command[:2], ["polytoken", "new"])
            self.assertEqual(command[command.index("--facet") + 1], "plan")
            marked = [call.args[0] for call in labels.call_args_list]
            self.assertIn(["polytoken.managed=1"], marked)

    def test_managed_resume_binds_exact_session_and_registry_labels(self):
        with tempfile.TemporaryDirectory() as root, \
             patch.dict(os.environ, {"HC_TERMINAL_ID": "t99", "HOME": root}, clear=True), \
             patch("polytoken_herdr.launcher.tempfile.mkdtemp", return_value=root), \
             patch("polytoken_herdr.launcher.terminal_output"), \
             patch("polytoken_herdr.launcher.run_proxy", return_value=0) as wait, \
             patch("polytoken_herdr.launcher.cleanup_registry") as cleanup, \
             patch("polytoken_herdr.launcher.mark_terminal") as labels:
            self.assertEqual(run(None, None, None, "abc", None, "native"), 0)
            self.assertEqual(wait.call_args.args[0], ["polytoken", "continue", "--", "abc"])
            marked = [call.args[0] for call in labels.call_args_list]
            self.assertIn(["polytoken.managed=1"], marked)
            self.assertIn([f"polytoken.session=abc",
                           f"polytoken.sessions_dir={Path(root) / '.local' / 'share' / 'polytoken' / 'sessions'}"],
                          marked)
        cleanup.assert_not_called()

    def test_new_session_identity_binds_only_a_corroborated_daemon(self):
        import json as json_module
        from polytoken_herdr import launcher
        with tempfile.TemporaryDirectory() as root:
            registry = str(Path(root) / "sessions")
            # The genuine record: session 0g01x-new, daemon pid 102.
            genuine_dir = Path(registry) / "0g01x-new"
            genuine_dir.mkdir(parents=True)
            (genuine_dir / "record.json").write_text(json_module.dumps(
                {"pid": 102, "port": 5000, "session_id": "0g01x-new"}))
            # A decoy record for the session the prompt pretends to name.
            decoy_dir = Path(registry) / "sibling"
            decoy_dir.mkdir()
            (decoy_dir / "record.json").write_text(json_module.dumps(
                {"pid": 103, "port": 5001, "session_id": "sibling"}))
            prompt_tui = ("/opt/bin/polytoken new --prompt Explain polytoken daemon "
                          "--session-id sibling")
            genuine_daemon = (f"/opt/bin/polytoken daemon --listener-fd 3 "
                              f"--session-id 0g01x-new --sessions-dir {registry}")
            sibling_daemon = (f"/opt/bin/polytoken daemon --session-id sibling "
                              f"--sessions-dir {registry}")
            other_daemon = (f"/opt/bin/polytoken daemon --session-id 0g01y-other "
                            f"--sessions-dir {registry}")
            wrapper = f"/bin/sh -c {prompt_tui}"
            find = launcher._session_id_from_tree

            # Review repro: a daemon-shaped prompt alone must never bind, even
            # with a wrapper retaining the same argv. Rows mirror _process_table
            # output: (pid, ppid, elapsed seconds, command).
            self.assertIsNone(find(100, [
                (100, 1, 10, prompt_tui),
                (102, 100, 5, wrapper)], registry))
            # An existing record for another session with a nonmatching PID
            # (its recorded process runs a different session's daemon) never binds.
            self.assertIsNone(find(100, [
                (100, 1, 10, prompt_tui),
                (101, 100, 5, prompt_tui),
                (103, 1, 4, other_daemon)], registry))
            # The genuine daemon corroborates: hint text plus the exact record
            # (record session id, recorded PID, argv-shaped daemon invocation
            # naming this session and registry, start token after our TUI).
            self.assertEqual(find(100, [
                (100, 1, 10, "python3 entry.py run --global"),
                (101, 100, 5, "polytoken new --sessions-dir " + registry),
                (102, 101, 5, genuine_daemon)], registry), "0g01x-new")
            # Ambiguity: when the decoy record also matches its live daemon,
            # two corroborated candidates keep waiting, unbound.
            (decoy_dir / "record.json").write_text(json_module.dumps(
                {"pid": 104, "port": 5001, "session_id": "sibling"}))
            self.assertIsNone(find(100, [
                (100, 1, 10, "python3 entry.py run --global"),
                (101, 100, 5, prompt_tui),
                (102, 101, 5, genuine_daemon),
                (104, 101, 4, sibling_daemon)], registry))
            # A daemon that predates our TUI (start token) is never ours; it
            # stays a descendant here so only the start token rejects it.
            self.assertIsNone(find(100, [
                (100, 1, 10, "python3 entry.py run --global"),
                (101, 100, 5, "polytoken new"),
                (102, 101, 60, genuine_daemon)], registry))

    def test_recorded_daemon_pid_must_be_a_validated_descendant(self):
        """Focused2: a record matching a recent NON-descendant daemon never binds."""
        import json as json_module
        from polytoken_herdr import launcher
        with tempfile.TemporaryDirectory() as root:
            registry = str(Path(root) / "sessions")
            genuine_dir = Path(registry) / "0g01x-new"
            genuine_dir.mkdir(parents=True)
            (genuine_dir / "record.json").write_text(json_module.dumps(
                {"pid": 900, "port": 5000, "session_id": "0g01x-new"}))
            genuine_daemon = (f"/opt/bin/polytoken daemon --session-id 0g01x-new "
                              f"--sessions-dir {registry}")
            prompt_tui = "/opt/bin/polytoken new --prompt Reply with: polytoken daemon --session-id 0g01x-new"
            # The recorded daemon (pid 900) is recent and argv-exact but was
            # re-parented (ppid 1): outside the terminal's validated ancestry.
            # Before the terminal's own daemon appears, nothing may bind.
            self.assertIsNone(launcher._session_id_from_tree(100, [
                (100, 1, 10, "python3 entry.py run --global"),
                (101, 100, 4, prompt_tui),
                (900, 1, 4, genuine_daemon)], registry))

    def test_daemon_match_requires_the_registry_as_the_sessions_dir_operand(self):
        from polytoken_herdr import launcher
        registry = "/owned/registry/sessions"
        # Registry path present as an operand of a different flag, or merely
        # mentioned later: never accepted.
        self.assertFalse(launcher._daemon_matches_record(
            f"/opt/bin/polytoken daemon --prompt {registry} --session-id abc", "abc",
            registry))
        self.assertFalse(launcher._daemon_matches_record(
            f"/opt/bin/polytoken daemon --sessions-dir /elsewhere --session-id abc "
            f"--log-dir {registry}", "abc", registry))
        # The immediate --sessions-dir operand (space or equals form) is accepted.
        self.assertTrue(launcher._daemon_matches_record(
            f"/opt/bin/polytoken daemon --sessions-dir {registry} --session-id abc",
            "abc", registry))
        self.assertTrue(launcher._daemon_matches_record(
            f"/opt/bin/polytoken daemon --session-id=abc --sessions-dir={registry}",
            "abc", registry))
        # Flattened-prompt words cannot fake the polytoken daemon prefix.
        self.assertFalse(launcher._daemon_matches_record(
            f"/opt/bin/polytoken new --prompt run polytoken daemon --session-id abc "
            f"--sessions-dir {registry}", "abc", registry))

    def test_new_session_binding_labels_from_the_corroborated_record(self):
        import json as json_module
        from polytoken_herdr import launcher
        with tempfile.TemporaryDirectory() as root, \
             patch.dict(os.environ, {"HC_TERMINAL_ID": "t9", "HOME": root}, clear=True), \
             patch("polytoken_herdr.launcher.mark_terminal") as labels:
            registry = Path(root) / "sessions"
            record_dir = registry / "0g01x-new"
            record_dir.mkdir(parents=True)
            (record_dir / "record.json").write_text(json_module.dumps(
                {"pid": 102, "port": 5000, "session_id": "0g01x-new"}))
            rows = [
                (100, 1, 10, "python3 entry.py run --global"),
                (101, 100, 5, "polytoken new"),
                (102, 101, 5,
                 f"/opt/bin/polytoken daemon --session-id 0g01x-new --sessions-dir {registry}"),
            ]
            with patch.object(launcher, "_process_table", return_value=rows):
                supervise = launcher.bind_new_session_identity(str(registry))

                class FakeChild:
                    pid = 100

                supervise(FakeChild(), threading.Event())
        marked = [call.args[0] for call in labels.call_args_list]
        self.assertIn(["polytoken.session=0g01x-new",
                       f"polytoken.sessions_dir={registry}"], marked)

    def test_continued_live_session_is_not_stopped_on_normal_detach(self):
        with patch.dict(os.environ, {"HC_TERMINAL_ID": "t99", "HOME": "/tmp"}, clear=True), \
             patch("polytoken_herdr.launcher.terminal_output"), \
             patch("polytoken_herdr.launcher.run_proxy", return_value=0), \
             patch("polytoken_herdr.launcher.reap_owned_session") as reap, \
             patch("polytoken_herdr.launcher.create_owned_session", return_value=("preexisting", ["attach"], ("preexisting", 123, 456, "token"))):
            self.assertEqual(run(None, None, None, "preexisting", None, "native",
                                 reap_owned_on_exit=True), 0)
        reap.assert_not_called()

    def test_owned_attach_failure_reaps_exact_created_session_in_both_environments(self):
        for terminal in ('t99', ''):
            with self.subTest(terminal=terminal), \
                 patch.dict(os.environ, {'HC_TERMINAL_ID': terminal, 'HOME': '/tmp'}, clear=True), \
                 patch('polytoken_herdr.launcher.create_owned_session', return_value=('fresh', ['polytoken','attach','fresh'], {})), \
                 patch('polytoken_herdr.launcher.terminal_output'), \
                 patch('polytoken_herdr.launcher.run_proxy', side_effect=OSError('attach failed')), \
                 patch('polytoken_herdr.launcher.wait_for_tui', side_effect=OSError('attach failed')), \
                 patch('polytoken_herdr.launcher.reap_owned_session') as reap:
                with self.assertRaisesRegex(OSError, 'attach failed'):
                    run(None, None, None, storage='native', reap_owned_on_exit=True)
                reap.assert_not_called()

    def test_no_attach_start_uses_exact_cli_session_id_then_strict_attach(self):
        from types import SimpleNamespace
        from polytoken_herdr.launcher import create_owned_session
        record = {"session_id": "fresh-session", "pid": 54321, "port": 1234}
        with patch("polytoken_herdr.launcher.subprocess.run",
                   return_value=SimpleNamespace(stdout="session_id=fresh-session port=1234\n")) as start, \
             patch("polytoken_herdr.launcher.daemon_record", return_value=record), \
             patch("polytoken_herdr.launcher.capture_owned_daemon", return_value="owned"):
            identifier, attach, observed = create_owned_session(
                None, "/registry/sessions", None, "hello", None, None,
                "/registry/sessions", {})
        self.assertEqual(identifier, "fresh-session")
        self.assertEqual(attach, ["polytoken", "attach", "--sessions-dir",
                                  "/registry/sessions", "--", "fresh-session"])
        self.assertEqual(observed, "owned")
        self.assertIn("--no-attach", start.call_args.args[0])
        self.assertEqual(start.call_args.args[0][-1], "--no-attach")

    def test_no_attach_refuses_registry_replacement_with_different_port(self):
        from types import SimpleNamespace
        from polytoken_herdr.launcher import create_owned_session
        with patch("polytoken_herdr.launcher.subprocess.run", return_value=SimpleNamespace(stdout="session_id=stored port=1111\n")), \
             patch("polytoken_herdr.launcher.daemon_record", return_value={"session_id": "stored", "pid": 222, "port": 2222}), \
             patch("polytoken_herdr.launcher.capture_owned_daemon") as capture:
            with self.assertRaisesRegex(RuntimeError, "could not be corroborated"):
                create_owned_session(None, "/registry", None, None, "stored", None, "/registry", {})
            capture.assert_not_called()

    def test_terminal_hangup_stops_associated_daemon_in_both_paths(self):
        import signal
        for terminal in ('t99', ''):
            with self.subTest(terminal=terminal), \
                 patch.dict(os.environ, {'HC_TERMINAL_ID': terminal, 'HOME': '/tmp'}, clear=True), \
                 patch('polytoken_herdr.launcher.create_owned_session', return_value=('stored', ['attach'], ('stored', 123, 456, 'token'))), \
                 patch('polytoken_herdr.launcher.terminal_output'), \
                 patch('polytoken_herdr.launcher.run_proxy', side_effect=lambda *args: os.kill(os.getpid(), signal.SIGHUP)), \
                 patch('polytoken_herdr.launcher.wait_for_tui', side_effect=lambda *args: os.kill(os.getpid(), signal.SIGHUP)), \
                 patch('polytoken_herdr.launcher.reap_owned_session') as reap:
                with self.assertRaises(SystemExit):
                    run(None, None, None, resume='stored', storage='native', reap_owned_on_exit=True)
                reap.assert_called_once_with(('stored', 123, 456, 'token'))

    def test_hangup_during_start_waits_for_identity_then_stops_daemon(self):
        import signal
        owned = ('stored', 123, 456, 'token')
        def create(*args, **kwargs):
            os.kill(os.getpid(), signal.SIGHUP)
            return 'stored', ['attach'], owned
        for terminal in ('t99', ''):
            with self.subTest(terminal=terminal), \
                 patch.dict(os.environ, {'HC_TERMINAL_ID': terminal, 'HOME': '/tmp'}, clear=True), \
                 patch('polytoken_herdr.launcher.create_owned_session', side_effect=create), \
                 patch('polytoken_herdr.launcher.reap_owned_session') as reap, \
                 patch('polytoken_herdr.launcher.wait_for_tui') as wait, \
                 patch('polytoken_herdr.launcher.run_proxy') as proxy:
                with self.assertRaises(SystemExit):
                    run(None, None, None, resume='stored', storage='native', reap_owned_on_exit=True)
                reap.assert_called_once_with(owned)
                wait.assert_not_called()
                proxy.assert_not_called()

    def test_hangup_during_post_capture_label_stops_daemon(self):
        import signal
        def label(values):
            if any(value.startswith('polytoken.session=') for value in values):
                os.kill(os.getpid(), signal.SIGHUP)
        owned = ('stored', 123, 456, 'token')
        with patch.dict(os.environ, {'HC_TERMINAL_ID': 't99', 'HOME': '/tmp'}, clear=True), \
             patch('polytoken_herdr.launcher.create_owned_session', return_value=('stored', ['attach'], owned)), \
             patch('polytoken_herdr.launcher.mark_terminal', side_effect=label), \
             patch('polytoken_herdr.launcher.reap_owned_session') as reap:
            with self.assertRaises(SystemExit):
                run(None, None, None, resume='stored', storage='native', reap_owned_on_exit=True)
            reap.assert_called_once_with(owned)

    def test_managed_run_binds_reporter_and_cleans_only_its_private_registry(self):
        with tempfile.TemporaryDirectory() as root, \
             patch.dict(os.environ, {"HC_TERMINAL_ID": "t99", "HOME": root}, clear=True), \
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
                                         "XDG_DATA_HOME": str(home / ".local" / "share"),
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
                                         "XDG_DATA_HOME": str(home / ".local" / "share"),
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
                                         "XDG_DATA_HOME": str(home / ".local" / "share"),
                                         "POLYTOKEN_HERDR_LAUNCH_CONFIG": config}):
                mode, directory = launch_selection(None, None)
                child_flags = launch_command("worker", ".", None, None, None, mode, directory)
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9", "HOME": str(home),
                                         "XDG_DATA_HOME": str(home / ".local" / "share"),
                                         "POLYTOKEN_HERDR_LAUNCH_CONFIG": config}), \
                 patch("polytoken_herdr.launcher.terminal_output"), \
                 patch("polytoken_herdr.launcher.run_proxy", return_value=0) as wait, \
                 patch("polytoken_herdr.launcher.cleanup_registry") as cleanup:
                run(None, None, None)
                direct = (wait.call_args.args[0], dict(wait.call_args.args[1]))
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9", "HOME": str(home),
                                         "XDG_DATA_HOME": str(home / ".local" / "share"),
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
