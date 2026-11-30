# pattern: Imperative Shell tests (hc surface is faked; nothing spawns)
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from polytoken_herdr import view
from polytoken_herdr.launcher import attach_command, run_attach
from polytoken_herdr.view import HcError, close_view, identity, is_ready, start_terminal, \
    view_name, view_terminal

MISSING_CONFIG = "/nonexistent/polytoken-herdr/launch.json"


def record(address="t9", state="live", labels=None, **extra):
    document = {"address": address, "name": "named", "state": state,
                "labels": {"polytoken.view": "1", **(labels or {})},
                "reported": False, "status": None}
    document.update(extra)
    return document


class FakeHc:
    """Scripted hc: records every argv and returns queued outputs or raises."""

    def __init__(self, *responses):
        self.calls = []
        self.responses = list(responses)

    def __call__(self, arguments, timeout=view.HC_TIMEOUT):
        self.calls.append(list(arguments))
        outcome = self.responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome if isinstance(outcome, str) else json.dumps(outcome)

    def calls_of(self, operation):
        return [call for call in self.calls if call[0] == operation]


class ViewNameTests(unittest.TestCase):
    def test_name_is_deterministic_valid_and_registry_sensitive(self):
        first = view_name("Session.A-b_1", "/registry/one")
        self.assertEqual(first, view_name("Session.A-b_1", "/registry/one"))
        self.assertLessEqual(len(first), 32)
        self.assertRegex(first, r"^polytoken-[a-z0-9_-]+$")
        self.assertNotEqual(first, view_name("Session.A-b_1", "/registry/two"))
        self.assertNotEqual(first, view_name("other", "/registry/one"))


class ViewTerminalTests(unittest.TestCase):
    def setUp(self):
        isolated = patch.dict(os.environ, {"POLYTOKEN_HERDR_LAUNCH_CONFIG": MISSING_CONFIG})
        isolated.start()
        self.addCleanup(isolated.stop)

    def test_creation_pins_exact_association_and_lifetime(self):
        fake = FakeHc({"terminals": []}, {"terminals": []}, {"address": "t9"}, record("t9"))
        with patch.object(view, "hc", fake):
            document = view_terminal("sess.1", sessions_dir="/registry/sessions", cwd="/project")
        run_call = fake.calls_of("run")[0]
        self.assertIn("--bg", run_call)
        self.assertIn("--no-parent", run_call)
        self.assertIn("--outlive-parent", run_call)
        self.assertIn("--name", run_call)
        self.assertIn(view_name("sess.1", "/registry/sessions"), run_call)
        for label in ("polytoken.session=sess.1", "polytoken.view=1",
                      "polytoken.sessions_dir=/registry/sessions"):
            self.assertIn(label, run_call)
        self.assertEqual(["--cwd", "/project"], run_call[run_call.index("--cwd"):][:2])
        entry = run_call[run_call.index("attach") - 2:]
        self.assertEqual(entry[2:7], ["attach", "--session", "sess.1",
                                      "--sessions-dir", "/registry/sessions"])
        self.assertEqual(entry[7], "--global")
        self.assertTrue(document["created"])
        document = json.loads(json.dumps(document))
        self.assertEqual(document["terminal"], "t9")
        self.assertEqual(document["session"], "sess.1")
        self.assertEqual(document["sessions_dir"], "/registry/sessions")

    def test_created_document_reports_terminal_identity(self):
        fake = FakeHc({"terminals": []}, {"terminals": []}, {"address": "t9"}, record("t9"))
        with patch.object(view, "hc", fake):
            document = view_terminal("abc", sessions_dir="/r")
        self.assertTrue(document["created"])
        self.assertFalse(document["reported"])
        self.assertNotIn("ready", document)

    def test_existing_matching_live_terminal_is_reused_without_creation(self):
        existing = record("t5", labels={"polytoken.session": "abc",
                                        "polytoken.sessions_dir": "/r"})
        fake = FakeHc({"terminals": [{"address": "t5", "state": "live"}]}, existing)
        with patch.object(view, "hc", fake):
            document = view_terminal("abc", sessions_dir="/r")
        self.assertEqual(fake.calls_of("run"), [])
        self.assertFalse(document["created"])
        self.assertEqual(document["terminal"], "t5")

    def test_reuse_requires_the_exact_registry_label(self):
        existing = record("t5", labels={"polytoken.session": "abc",
                                        "polytoken.sessions_dir": "/other"})
        fake = FakeHc({"terminals": [{"address": "t5", "state": "live"}]}, existing,
                      {"terminals": []}, {"address": "t9"}, record("t9"))
        with patch.object(view, "hc", fake):
            document = view_terminal("abc", sessions_dir="/r")
        self.assertTrue(document["created"])

    def test_concurrent_retry_reuses_the_winning_terminal(self):
        existing = record("t5", labels={"polytoken.session": "abc",
                                        "polytoken.sessions_dir": "/r"})
        fake = FakeHc({"terminals": []}, {"terminals": []},
                      HcError("hc run failed: name taken"),
                      {"terminals": []},
                      {"terminals": [{"address": "t5", "state": "live"}]}, existing)
        with patch.object(view, "hc", fake):
            document = view_terminal("abc", sessions_dir="/r")
        self.assertFalse(document["created"])
        self.assertEqual(document["terminal"], "t5")

    def test_creation_failure_without_a_matching_terminal_raises(self):
        fake = FakeHc({"terminals": []}, {"terminals": []}, HcError("hc run failed"),
                      {"terminals": []}, {"terminals": []})
        with patch.object(view, "hc", fake):
            with self.assertRaises(HcError):
                view_terminal("abc", sessions_dir="/r")

    def test_invalid_session_id_is_rejected_before_any_hc_call(self):
        fake = FakeHc()
        with patch.object(view, "hc", fake):
            with self.assertRaises(ValueError):
                view_terminal("../escape")
        self.assertEqual(fake.calls, [])

    def test_wait_ready_reports_readiness_separately_from_creation(self):
        ready = record("t9", reported=True, status="idle")
        fake = FakeHc({"terminals": []}, {"terminals": []}, {"address": "t9"}, ready)
        with patch.object(view, "hc", fake):
            document = view_terminal("abc", sessions_dir="/r", wait_ready_seconds=1)
        self.assertTrue(document["created"])
        self.assertTrue(document["ready"])
        self.assertEqual(document["wait"], "reported")
        self.assertEqual(document["status"], "idle")

    def test_managed_session_terminal_is_reused_without_a_second_tui(self):
        managed = record("t5", labels={"polytoken.session": "abc",
                                       "polytoken.managed": "1",
                                       "polytoken.sessions_dir": "/r"})
        fake = FakeHc({"terminals": []},
                      {"terminals": [{"address": "t5", "state": "live"}]}, managed)
        with patch.object(view, "hc", fake):
            document = view_terminal("abc", sessions_dir="/r")
        self.assertEqual(fake.calls_of("run"), [])
        self.assertFalse(document["created"])
        self.assertEqual(document["terminal"], "t5")

    def test_request_error_after_creation_discards_a_finished_terminal(self):
        finished = record("t9", state="finished", exit_code=1)
        fake = FakeHc({"terminals": []}, {"terminals": []}, {"address": "t9"},
                      HcError("hc get failed"), finished)
        with patch.object(view, "hc", fake):
            with self.assertRaises(HcError):
                view_terminal("abc", sessions_dir="/r", wait_ready_seconds=0.05)
        self.assertIn(["rm", "t9"], fake.calls)

    def test_request_error_after_creation_keeps_a_live_terminal_for_retry(self):
        live = record("t9", labels={"polytoken.view.started": "1"})
        fake = FakeHc({"terminals": []}, {"terminals": []}, {"address": "t9"},
                      HcError("hc get failed"), live)
        with patch.object(view, "hc", fake):
            with self.assertRaises(HcError):
                view_terminal("abc", sessions_dir="/r", wait_ready_seconds=0.05)
        self.assertEqual(fake.calls_of("rm"), [])


class ReadyTests(unittest.TestCase):
    def test_ready_reflects_the_pinned_agent_statuses_or_the_reported_flag(self):
        self.assertTrue(is_ready(record(reported=True)))
        self.assertFalse(is_ready(record(reported=False)))
        self.assertEqual(set(view.AGENT_STATES), {"working", "idle", "blocked", "done", "error"})
        for status in view.AGENT_STATES:
            for reported in (False, True):
                self.assertTrue(is_ready(record(status=status, reported=reported)),
                                f"status {status!r} is readiness evidence")
        self.assertFalse(is_ready(record()))
        self.assertFalse(is_ready(record(status="starting")))
        self.assertFalse(is_ready(record(status="exited")))

    def test_readiness_evidence_stays_distinct_from_attachment(self):
        self.assertTrue(is_ready(record("t9", state="finished", status="done")),
                        "a reported status is evidence even after the terminal ends")
        self.assertFalse(view.attachment_ready(
            record("t9", state="finished", status="done")),
            "evidence on an ended terminal is not a live attachment")

    def test_ended_terminals_are_never_ready_or_claimed_reported(self):
        for status in view.AGENT_STATES:
            document = identity(record("t9", state="finished", exit_code=1,
                                       status=status),
                                "s", None, True, True)
            self.assertEqual(document["wait"], "finished")
            self.assertFalse(document["ready"])
            self.assertEqual(document["state"], "finished")

    def test_attachment_ready_requires_reporter_evidence_on_a_live_terminal(self):
        self.assertFalse(is_ready(record(labels={"polytoken.view.started": "1"})))
        self.assertFalse(view.attachment_ready(
            record(labels={"polytoken.view.started": "1"})),
            "a started marker alone must never claim attachment")
        self.assertTrue(view.attachment_ready(record(reported=True)))
        self.assertTrue(view.attachment_ready(record(status="idle")))
        self.assertFalse(view.attachment_ready(
            record("t9", state="finished", reported=True,
                   labels={"polytoken.view.started": "1"})))
        self.assertFalse(view.attachment_ready(record()))

    def test_wait_ready_never_claims_attachment_from_the_started_marker(self):
        started = record("t9", labels={"polytoken.view.started": "1"})
        fake = FakeHc(record("t9"), *([started] * 60))
        with patch.object(view, "hc", fake), \
             patch.object(view, "POLL_SECONDS", 0.01):
            document = view.wait_ready("t9", 0.1)
        self.assertEqual(document["state"], "live")
        self.assertFalse(view.attachment_ready(document))

    def test_wait_ready_classifies_reported_finished_and_timeout(self):
        ready = record("t9", reported=True, status="idle")
        finished = record("t8", state="finished", exit_code=1)
        stale = record("t6", state="finished", exit_code=1, reported=True,
                       labels={"polytoken.view.started": "1"})
        pending = record("t7", labels={"polytoken.view.started": "1"})
        with patch.object(view, "hc", FakeHc(ready, ready)), \
             patch.object(view, "POLL_SECONDS", 0.01):
            reported = view.wait_ready("t9", 1)
        self.assertEqual(reported["state"], "live")
        # identity() classifications; a finished terminal is never ready even
        # when hc's reported flag persisted past a failed attach.
        self.assertEqual(identity(ready, "s", None, True, True)["wait"], "reported")
        self.assertEqual(identity(finished, "s", None, True, True)["wait"], "finished")
        stale_document = identity(stale, "s", None, True, True)
        self.assertEqual(stale_document["wait"], "finished")
        self.assertFalse(stale_document["ready"])
        self.assertEqual(identity(pending, "s", None, True, True)["wait"], "timeout")
        self.assertFalse(identity(pending, "s", None, True, True)["ready"])
        self.assertTrue(identity(pending, "s", None, True, True)["started"])

    def test_wait_ready_stops_on_a_finished_terminal(self):
        fake = FakeHc(record("t9", state="finished", exit_code=1))
        with patch.object(view, "hc", fake):
            document = view.wait_ready("t9", 5)
        self.assertEqual(document["state"], "finished")
        self.assertEqual(len(fake.calls), 1)

    def test_wait_ready_stops_when_a_live_agent_reports_done_or_error(self):
        for status in ("done", "error"):
            fake = FakeHc(record("t9", status=status))
            with patch.object(view, "hc", fake):
                document = view.wait_ready("t9", 5)
            self.assertEqual(document["state"], "live")
            self.assertEqual(document["status"], status)
            self.assertEqual(len(fake.calls), 1)


class CloseViewTests(unittest.TestCase):
    def test_refuses_a_terminal_without_the_view_label(self):
        plain = record("t9")
        plain["labels"] = {}
        fake = FakeHc(plain)
        with patch.object(view, "hc", fake):
            with self.assertRaises(ValueError):
                close_view("t9")
        self.assertEqual(fake.calls_of("kill"), [])

    def test_refuses_a_different_session_label(self):
        fake = FakeHc(record("t9", labels={"polytoken.session": "one"}))
        with patch.object(view, "hc", fake):
            with self.assertRaises(ValueError):
                close_view("t9", "two")
        self.assertEqual(fake.calls_of("kill"), [])

    def test_kills_the_live_view_terminal_only(self):
        labels = {"polytoken.session": "abc", "polytoken.sessions_dir": "/r"}
        fake = FakeHc(record("t9", labels=labels), "",
                      record("t9", state="finished", labels=labels))
        with patch.object(view, "hc", fake):
            ended = close_view("t9", "abc")
        self.assertEqual(fake.calls_of("kill"), [["kill", "t9"]])
        self.assertTrue(ended[1])

    def test_refuses_a_managed_session_terminal_explicitly(self):
        managed = record("t5", labels={"polytoken.managed": "1",
                                       "polytoken.session": "abc"})
        managed["labels"].pop("polytoken.view")
        fake = FakeHc(managed)
        with patch.object(view, "hc", fake):
            with self.assertRaises(ValueError) as caught:
                close_view("t5")
        self.assertIn("managed session terminal", str(caught.exception))
        self.assertEqual(fake.calls_of("kill"), [])

    def test_finished_terminal_is_reported_not_killed(self):
        fake = FakeHc(record("t9", state="finished", exit_code=0))
        with patch.object(view, "hc", fake):
            ended = close_view("t9")
        self.assertEqual(fake.calls_of("kill"), [])
        self.assertFalse(ended[1])


class StartTerminalTests(unittest.TestCase):
    def setUp(self):
        isolated = patch.dict(os.environ, {"POLYTOKEN_HERDR_LAUNCH_CONFIG": MISSING_CONFIG})
        isolated.start()
        self.addCleanup(isolated.stop)

    def test_resume_forwards_continue_with_exact_session_label(self):
        fake = FakeHc({"terminals": []}, {"terminals": []},
                      {"address": "t7"}, record("t7"))
        with patch.object(view, "hc", fake):
            document = start_terminal(config=None, resume="stored.1", prompt="ignored",
                                      storage="native")
        run_call = fake.calls_of("run")[0]
        self.assertIn("--continue", run_call)
        self.assertEqual(run_call[run_call.index("--continue") + 1], "stored.1")
        self.assertIn("polytoken.session=stored.1", run_call)
        self.assertNotIn("--model", run_call)
        self.assertNotIn("--prompt", run_call)
        self.assertNotIn("--facet", run_call)
        self.assertTrue(document["created"])
        self.assertEqual(document["session"], "stored.1")

    def test_resume_rejects_a_facet(self):
        with patch.object(view, "hc", FakeHc()):
            with self.assertRaises(ValueError):
                start_terminal(config=None, resume="abc", facet="plan")

    def test_resume_reuses_a_live_managed_terminal_even_with_owned_cleanup_opt_in(self):
        existing = record("t5", labels={"polytoken.session": "stored.1",
                                        "polytoken.managed": "1",
                                        "polytoken.sessions_dir": "/r"})
        fake = FakeHc({"terminals": [{"address": "t5", "state": "live"}]}, existing)
        with patch.object(view, "hc", fake):
            document = start_terminal(config=None, resume="stored.1", sessions_dir="/r",
                                      reap_owned_on_exit=True)
        self.assertEqual(fake.calls_of("run"), [])
        self.assertFalse(document["created"])
        self.assertEqual(document["terminal"], "t5")

    def test_invalid_storage_selection_fails_before_any_terminal(self):
        fake = FakeHc()
        with patch.object(view, "hc", fake):
            with self.assertRaises(ValueError):
                start_terminal(storage="explicit")
        self.assertEqual(fake.calls, [])

    def test_launch_flags_labels_and_lifetime_reach_hc(self):
        fake = FakeHc({"address": "t7"}, record("t7"))
        with patch.object(view, "hc", fake):
            document = start_terminal(cwd="/project", config=None, model="m", prompt="p",
                                      storage="explicit", sessions_dir="/r/sessions",
                                      name="worker", labels=["team=one"])
        run_call = fake.calls_of("run")[0]
        self.assertIn("--no-parent", run_call)
        self.assertIn("--outlive-parent", run_call)
        self.assertIn("polytoken.managed=1", run_call)
        self.assertIn("team=one", run_call)
        self.assertEqual(["--storage", "explicit", "--sessions-dir", "/r/sessions",
                          "--model", "m", "--prompt", "p"],
                         run_call[run_call.index("--storage"):][:8])
        self.assertTrue(document["created"])
        self.assertEqual(document["sessions_dir"], "/r/sessions")

    def test_owned_cleanup_flag_reaches_inner_run_argv_for_new_session(self):
        fake = FakeHc({"address": "t7"}, record("t7"))
        with patch.object(view, "hc", fake):
            start_terminal(config=None, reap_owned_on_exit=True)
        run_call = fake.calls_of("run")[0]
        self.assertIn("--reap-owned-on-exit", run_call)

    def test_owned_cleanup_flag_reaches_inner_run_argv_for_continuation(self):
        fake = FakeHc({"terminals": []}, {"terminals": []},
                      {"address": "t7"}, record("t7"))
        with patch.object(view, "hc", fake):
            start_terminal(config=None, resume="stored.1", reap_owned_on_exit=True)
        run_call = fake.calls_of("run")[0]
        self.assertIn("--reap-owned-on-exit", run_call)
        self.assertIn("--continue", run_call)

    def test_owned_cleanup_upgrades_disposable_storage_before_labels_and_child_flags(self):
        fake = FakeHc({"address": "t7"}, record("t7"))
        with tempfile.TemporaryDirectory() as root:
            home = str(Path(root).resolve())
            with patch.dict(os.environ, {"HOME": home,
                                         "XDG_DATA_HOME": str(Path(home) / ".local" / "share")},
                            clear=False), patch.object(view, "hc", fake):
                document = start_terminal(config=None, reap_owned_on_exit=True)
        derived = str(Path(home) / ".local" / "share" / "polytoken" / "sessions")
        run_call = fake.calls_of("run")[0]
        self.assertEqual(document["sessions_dir"], derived)
        self.assertIn(f"polytoken.sessions_dir={derived}", run_call)
        self.assertIn("--storage", run_call)
        self.assertEqual(run_call[run_call.index("--storage") + 1], "native")

    def test_native_selection_is_validated_from_the_caller_environment(self):
        fake = FakeHc({"address": "t7"}, record("t7"))
        with tempfile.TemporaryDirectory() as root:
            home = str(Path(root).resolve())
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "", "HOME": home,
                                        "XDG_DATA_HOME": str(Path(home) / ".local" / "share")},
                            clear=False), \
                 patch.object(view, "hc", fake):
                document = start_terminal(config=None, storage="native")
        derived = str(Path(home) / ".local" / "share" / "polytoken" / "sessions")
        # Exact registry ownership at creation, even for new native sessions.
        self.assertEqual(document["sessions_dir"], derived)
        self.assertIn(f"polytoken.sessions_dir={derived}", fake.calls_of("run")[0])

    def test_resume_records_the_derived_native_registry_and_a_deterministic_name(self):
        fake = FakeHc({"terminals": []}, {"terminals": []},
                      {"address": "t7"}, record("t7"))
        with tempfile.TemporaryDirectory() as root:
            home = str(Path(root).resolve())
            with patch.dict(os.environ, {"HOME": home,
                                        "XDG_DATA_HOME": str(Path(home) / ".local" / "share")},
                            clear=False), \
                 patch.object(view, "hc", fake):
                document = start_terminal(config=None, resume="stored.1",
                                          storage="native")
        derived = str(Path(home) / ".local" / "share" / "polytoken" / "sessions")
        run_call = fake.calls_of("run")[0]
        self.assertIn(f"polytoken.sessions_dir={derived}", run_call)
        self.assertIn(view_name("stored.1", derived), run_call)
        self.assertNotIn("--sessions-dir", run_call)
        self.assertEqual(document["sessions_dir"], derived)

    def test_concurrent_exact_continuation_converges_on_the_winner(self):
        existing = record("t5", labels={"polytoken.session": "stored.1",
                                        "polytoken.managed": "1",
                                        "polytoken.sessions_dir": "/r"})
        fake = FakeHc({"terminals": []}, {"terminals": []},
                      HcError("hc run failed: name taken"),
                      {"terminals": []},
                      {"terminals": [{"address": "t5", "state": "live"}]}, existing)
        with patch.object(view, "hc", fake):
            document = start_terminal(config=None, resume="stored.1",
                                      sessions_dir="/r")
        self.assertFalse(document["created"])
        self.assertEqual(document["terminal"], "t5")


class IdentityTests(unittest.TestCase):
    def test_identity_prefers_an_explicit_session_and_never_leaks_environment(self):
        document = identity(record("t9", labels={"polytoken.session": "from-label"}),
                            "explicit", "/r", True, False)
        self.assertEqual(document["session"], "explicit")
        self.assertEqual(sorted(document),
                         ["created", "name", "reported", "session", "sessions_dir",
                          "started", "state", "status", "terminal"])
        document = identity(record("t9", labels={"polytoken.session": "from-label"}),
                            None, None, True, True)
        self.assertEqual(document["session"], "from-label")
        self.assertIn("ready", document)

    def test_identity_carries_the_reported_flag_as_data(self):
        self.assertFalse(identity(record(), "s", None, True, False)["reported"])
        self.assertTrue(identity(record(reported=True), "s", None, True, False)["reported"])

    def test_identity_counts_a_live_done_or_error_status_as_reported(self):
        for status in ("done", "error"):
            document = identity(record("t9", status=status), "s", None, True, True)
            self.assertTrue(document["ready"])
            self.assertEqual(document["wait"], "reported")
            self.assertEqual(document["status"], status)


class EmptyValueTests(unittest.TestCase):
    """Explicit empty values are forwarded literally, never dropped."""

    def test_start_forwards_empty_prompt_model_and_facet(self):
        fake = FakeHc({"address": "t7"}, record("t7"))
        with patch.object(view, "hc", fake):
            start_terminal(config=None, model="", prompt="", facet="")
        run_call = fake.calls_of("run")[0]
        self.assertEqual(run_call[run_call.index("--prompt") + 1], "")
        self.assertEqual(run_call[run_call.index("--model") + 1], "")
        self.assertEqual(run_call[run_call.index("--facet") + 1], "")

    def test_empty_continue_is_rejected_not_treated_as_a_new_session(self):
        fake = FakeHc()
        with patch.object(view, "hc", fake):
            with self.assertRaises(ValueError):
                start_terminal(config=None, resume="")
        self.assertEqual(fake.calls, [])

    def test_empty_sessions_directory_is_rejected_everywhere(self):
        from polytoken_herdr import launchconfig
        with patch.object(view, "hc", FakeHc()):
            with self.assertRaises(ValueError):
                view_terminal("abc", sessions_dir="")
            with self.assertRaises(ValueError):
                start_terminal(config=None, sessions_dir="")
        with self.assertRaises(ValueError):
            launchconfig.resolve_selection("", None, launchconfig.UNCONFIGURED)


class AttachCommandTests(unittest.TestCase):
    """run_attach drives a direct TUI child; the hc surface here is faked."""

    def setUp(self):
        isolated = patch.dict(os.environ,
                              {"POLYTOKEN_HERDR_LAUNCH_CONFIG": MISSING_CONFIG})
        isolated.start()
        self.addCleanup(isolated.stop)

    def test_strict_attach_argv_never_resumes_or_creates(self):
        command = attach_command("/r/sessions", None, "abc")
        self.assertEqual(command, ["polytoken", "attach", "--sessions-dir", "/r/sessions", "--", "abc"])
        self.assertNotIn("continue", command)
        self.assertNotIn("new", command)
        self.assertNotIn("reap", command)

    def test_run_attach_inside_hc_binds_reporter_and_never_cleans(self):
        from polytoken_herdr import launcher
        with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9"}, clear=False), \
             patch.object(launcher, "mark_view_started") as marker, \
             patch.object(launcher, "wait_for_tui", return_value=0) as child:
            run_attach("abc", None, "/caller/sessions")
        command, env = child.call_args.args
        self.assertEqual(command, ["polytoken", "attach", "--sessions-dir",
                                   "/caller/sessions", "--", "abc"])
        self.assertEqual(env["HERDR_PANE_ID"], "t9")
        self.assertEqual(env["POLYTOKEN_HERDR_SESSIONS_DIR"], "/caller/sessions")
        self.assertIsNone(child.call_args.kwargs["supervise"])
        marker.assert_called_once()

    def test_attach_outside_hc_sets_no_started_marker(self):
        from polytoken_herdr import launcher
        with patch.dict(os.environ, {"HC_TERMINAL_ID": ""}, clear=False), \
             patch.object(launcher, "wait_for_tui", return_value=0), \
             patch.object(launcher, "mark_view_started") as marker:
            run_attach("abc", None, "/r")
        marker.assert_not_called()

    def test_run_attach_outside_hc_is_a_plain_strict_attach(self):
        from polytoken_herdr import launcher
        environment = patch.dict(os.environ, {"HC_TERMINAL_ID": ""}, clear=False)
        environment.start()
        self.addCleanup(environment.stop)
        with patch.object(launcher, "wait_for_tui", return_value=0) as child, \
             patch.object(launcher, "mark_view_started") as marker:
            self.assertEqual(run_attach("abc", None, "/r"), 0)
        self.assertEqual(child.call_args.args[0],
                         ["polytoken", "attach", "--sessions-dir", "/r", "--", "abc"])
        self.assertEqual(sorted(child.call_args.args[1]), sorted(os.environ))
        self.assertNotIn("supervise", child.call_args.kwargs)
        marker.assert_not_called()

    def test_run_attach_native_mode_derives_and_validates_the_registry(self):
        from polytoken_herdr import launcher
        with tempfile.TemporaryDirectory() as root:
            home = str(Path(root).resolve())
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9", "HOME": home,
                                         "XDG_DATA_HOME": str(Path(home) / ".local" / "share"),
                                         "POLYTOKEN_HERDR_LAUNCH_CONFIG": "/nonexistent/launch.json"},
                            clear=False), \
                 patch.object(launcher, "mark_view_started") as marker, \
                 patch.object(launcher, "wait_for_tui", return_value=0) as child:
                run_attach("abc")
        command, env = child.call_args.args
        # The child owns no registry: the derived root travels as data, not flags.
        self.assertEqual(command, ["polytoken", "attach", "--", "abc"])
        self.assertEqual(env["POLYTOKEN_HERDR_SESSIONS_DIR"],
                         str(Path(home) / ".local" / "share" / "polytoken" / "sessions"))
        marker.assert_called_once()

    def test_run_attach_supervises_the_view_with_the_session_record(self):
        from polytoken_herdr import launcher
        record_data = {"pid": 5, "port": 5000}
        with tempfile.TemporaryDirectory() as root:
            registry = (Path(root) / "sessions").resolve()
            (registry / "abc").mkdir(parents=True)
            (registry / "abc" / "record.json").write_text(json.dumps(record_data))
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9"}, clear=False), \
                 patch.object(launcher, "mark_view_started"), \
                 patch.object(launcher, "wait_for_tui", return_value=0) as child:
                run_attach("abc", None, str(registry))
        supervise = child.call_args.kwargs["supervise"]
        self.assertIsNotNone(supervise)

        class FakeChild:
            pass

        with patch.object(launcher, "watch_daemon") as watch:
            supervise(FakeChild(), threading.Event())
        watch.assert_called_once()
        self.assertEqual(watch.call_args.args[0], record_data)

    def test_run_attach_without_a_record_supervises_nothing(self):
        from polytoken_herdr import launcher
        with tempfile.TemporaryDirectory() as root:
            registry = (Path(root) / "sessions").resolve()
            registry.mkdir(parents=True)
            with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9"}, clear=False), \
                 patch.object(launcher, "mark_view_started"), \
                 patch.object(launcher, "wait_for_tui", return_value=0) as child:
                run_attach("abc", None, str(registry))
        self.assertIsNone(child.call_args.kwargs["supervise"])


class WatchdogTests(unittest.TestCase):
    """The viewer-side watchdog retires a view whose daemon is gone."""

    def test_daemon_record_reads_both_registry_layouts_and_skips_links(self):
        from polytoken_herdr.launcher import daemon_record
        with tempfile.TemporaryDirectory() as root:
            registry = Path(root) / "sessions"
            stored = {"pid": 5}
            (registry / "abc").mkdir(parents=True)
            (registry / "abc" / "record.json").write_text(json.dumps(stored))
            self.assertEqual(daemon_record(registry, "abc"), stored)
            (registry / "abc" / "record.json").unlink()
            v1 = Path(str(registry) + "-v1") / "abc"
            v1.mkdir(parents=True)
            (v1 / "record.json").write_text(json.dumps(stored))
            self.assertEqual(daemon_record(registry, "abc"), stored)
            (v1 / "record.json").unlink()
            self.assertIsNone(daemon_record(registry, "abc"))

    def test_watchdog_ends_the_child_only_when_the_daemon_process_is_gone(self):
        from polytoken_herdr import launcher
        gone = {"pid": 2**22}  # nothing lives at a pid this large on macOS
        self.assertTrue(launcher.daemon_process_gone(gone))
        self.assertFalse(launcher.daemon_process_gone({"pid": os.getpid()}))
        self.assertFalse(launcher.daemon_process_gone({"pid": "x"}))
        ended = []

        class FakeChild:
            def terminate(self):
                ended.append(True)

        with patch.object(launcher, "WATCHDOG_SECONDS", 0.01):
            launcher.watch_daemon(gone, FakeChild(), threading.Event())
        self.assertEqual(ended, [True])

    def test_watchdog_keeps_a_live_daemon_and_stops_with_the_event(self):
        from polytoken_herdr import launcher
        ended = []

        class FakeChild:
            def terminate(self):
                ended.append(True)

        stop = threading.Event()
        with patch.object(launcher, "WATCHDOG_SECONDS", 0.01):
            worker = threading.Thread(target=launcher.watch_daemon,
                                      args=({"pid": os.getpid()}, FakeChild(), stop))
            worker.start()
            time.sleep(0.1)
            stop.set()
            worker.join(timeout=2)
        self.assertEqual(ended, [])
        self.assertFalse(worker.is_alive())


if __name__ == "__main__":
    unittest.main()
