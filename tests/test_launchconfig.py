# pattern: Functional Core tests
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from polytoken_herdr import launchconfig
from polytoken_herdr.launchconfig import (
    LaunchConfig, bridge_connector_root, load, merged_environment, native_registry,
    parse_dotenv, read_environment_file, resolve_selection, validate_native_roots)

MISSING = "/nonexistent/polytoken-herdr/launch.json"
SECRET = "super-secret-value-7f3a"


def configured(document=None, name="launch.json", mode=0o600):
    """Write an owner-only configuration file and isolate config discovery."""
    root = Path(os.path.realpath(tempfile.mkdtemp(prefix="herdr-launch-")))
    path = root / name
    if document is not None:
        path.write_text(json.dumps(document))
        os.chmod(path, mode)
    return patch.dict(os.environ, {"POLYTOKEN_HERDR_LAUNCH_CONFIG": str(path)})


class LoadTests(unittest.TestCase):
    def test_missing_file_keeps_disposable_defaults(self):
        with configured():
            self.assertEqual(load(), launchconfig.UNCONFIGURED)

    def test_storage_modes_and_explicit_registry(self):
        for document, mode, directory in (
            ({"storage": {"mode": "native"}}, "native", None),
            ({"storage": {"mode": "explicit", "sessions_dir": "~/owned/sessions"}},
             "explicit", str(Path("~/owned/sessions").expanduser())),
            ({}, "disposable", None),
        ):
            with self.subTest(document=document), configured(document):
                settings = load()
                self.assertEqual(settings.storage_mode, mode)
                self.assertEqual(settings.sessions_dir, directory)

    def test_invalid_configurations_are_rejected(self):
        documents = (
            {"storage": {"mode": "retained"}},
            {"storage": {"mode": "explicit"}},
            {"storage": {"mode": "disposable", "sessions_dir": "/x"}},
            {"storage": {"mode": "native", "sessions_dir": "/x"}},
            {"storage": {"sessions_dir": "/x"}},
            {"unknown": True},
            {"environment": {"BAD-NAME": "x"}},
            {"environment": {"POLYTOKEN_HERDR_SESSIONS_DIR": "x"}},
            {"environment": {"HC_TERMINAL_ID": "x"}},
            {"environment": {"NAME": 3}},
            {"environment_files": "not-a-list"},
            "not-an-object",
        )
        for document in documents:
            with self.subTest(document=document), configured(document):
                with self.assertRaises(ValueError):
                    load()

    def test_relative_environment_files_resolve_against_the_config_directory(self):
        document = {"environment_files": ["neighbor.env"]}
        with configured(document) as controller:
            path = Path(os.environ["POLYTOKEN_HERDR_LAUNCH_CONFIG"])
            neighbor = path.parent / "neighbor.env"
            neighbor.write_text("FROM_RELATIVE=1\n")
            os.chmod(neighbor, 0o600)
            self.assertEqual(load().environment_files, (str(neighbor),))

    def test_invalid_json_and_permissions_are_rejected_without_content(self):
        with configured(None) as controller:
            path = Path(os.environ["POLYTOKEN_HERDR_LAUNCH_CONFIG"])
            path.write_text('{"storage": "broken')
            with self.assertRaises(ValueError) as caught:
                load()
            path.write_text(json.dumps({"storage": {"mode": "native"}}))
            os.chmod(path, 0o644)
            with self.assertRaises(ValueError) as permissive:
                load()
        self.assertNotIn("broken", str(caught.exception))
        self.assertIn("permissions", str(permissive.exception))

    def test_duplicate_json_keys_are_rejected(self):
        with configured(None) as controller:
            path = Path(os.environ["POLYTOKEN_HERDR_LAUNCH_CONFIG"])
            path.write_text('{"storage": {"mode": "native"}, "storage": {"mode": "explicit"}}')
            os.chmod(path, 0o600)
            with self.assertRaises(ValueError):
                load()

    def test_nul_bytes_in_json_strings_are_rejected(self):
        with configured(None) as controller:
            path = Path(os.environ["POLYTOKEN_HERDR_LAUNCH_CONFIG"])
            path.write_text('{"environment": {"NAME": "before\\u0000after"}}')
            os.chmod(path, 0o600)
            with self.assertRaises(ValueError):
                load()

    def test_unknown_key_errors_do_not_dump_key_or_value_text(self):
        with configured(None) as controller:
            path = Path(os.environ["POLYTOKEN_HERDR_LAUNCH_CONFIG"])
            path.write_text(json.dumps({"SECRETKEYNAME": "SECRETVALUE"}))
            os.chmod(path, 0o600)
            with self.assertRaises(ValueError) as caught:
                load()
        message = str(caught.exception)
        self.assertNotIn("SECRETKEYNAME", message)
        self.assertNotIn("SECRETVALUE", message)

    def test_invalid_environment_key_names_are_not_dumped(self):
        with configured({"environment": {"BAD KEY": "SECRETVALUE"}}):
            with self.assertRaises(ValueError) as caught:
                load()
        message = str(caught.exception)
        self.assertNotIn("BAD KEY", message)
        self.assertNotIn("SECRETVALUE", message)


class SelectionTests(unittest.TestCase):
    EXPLICIT = LaunchConfig("p", "explicit", "/configured/sessions", {}, ())
    NATIVE = LaunchConfig("p", "native", None, {}, ())

    def test_cli_selection_wins_over_configuration(self):
        for sessions, storage, config, resume, expected in (
            (None, None, self.EXPLICIT, False, ("explicit", "/configured/sessions")),
            (None, None, self.NATIVE, False, ("native", None)),
            (None, None, launchconfig.UNCONFIGURED, False, ("disposable", None)),
            ("/cli/sessions", "native", self.NATIVE, False, ("explicit", "/cli/sessions")),
            (None, "disposable", self.EXPLICIT, False, ("disposable", None)),
            (None, "native", self.EXPLICIT, False, ("native", None)),
            (None, None, self.EXPLICIT, True, ("native", None)),
            ("/cli/owned/sessions", None, self.NATIVE, True, ("explicit", "/cli/owned/sessions")),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(resolve_selection(sessions, storage, config, resume), expected)

    def test_conflicting_and_incomplete_selections_fail(self):
        conflicts = (
            ("/cli/sessions", "disposable", self.NATIVE, False),
            (None, "disposable", self.NATIVE, True),
            (None, "explicit", self.NATIVE, False),
            (None, "explicit", self.NATIVE, True),
        )
        for sessions, storage, config, resume in conflicts:
            with self.subTest(sessions=sessions, storage=storage, resume=resume):
                with self.assertRaises(ValueError):
                    resolve_selection(sessions, storage, config, resume)


class NativeRootTests(unittest.TestCase):
    HOME = {"HOME": "/home/operator"}

    def test_matching_roots_pass_and_missing_roots_fail(self):
        validate_native_roots("native", self.HOME, dict(self.HOME))
        with self.assertRaises(ValueError):
            validate_native_roots("native", {}, {})

    def test_relative_or_nul_roots_are_rejected(self):
        for env in ({"HOME": "operator"}, {"HOME": "/home/\0x"},
                    {"XDG_DATA_HOME": "relative/data"}, {"XDG_DATA_HOME": "/da\0ta"}):
            with self.subTest(env=env):
                with self.assertRaises(ValueError):
                    validate_native_roots("native", dict(self.HOME, **env), dict(self.HOME))

    def test_changed_home_or_data_root_is_rejected_without_values(self):
        for changed in ({"HOME": "/home/other"}, {"XDG_DATA_HOME": "/home/other/data"}):
            effective = dict(self.HOME, **changed)
            with self.subTest(changed=changed):
                with self.assertRaises(ValueError) as caught:
                    validate_native_roots("native", effective, dict(self.HOME))
                message = str(caught.exception)
                self.assertNotIn("/home", message)
                self.assertNotIn("other", message)

    def test_non_native_modes_skip_validation(self):
        validate_native_roots("disposable", {"HOME": "/a"}, {"HOME": "/b"})
        validate_native_roots("explicit", {}, {})

    def test_bridge_registry_must_be_the_native_data_root_when_enabled(self):
        root = "/home/operator/.local/share/polytoken"
        matching = dict(self.HOME, POLYTOKEN_BRIDGE_ENABLE="1", BRIDGE_SESSIONS_DIR=root)
        validate_native_roots("native", matching, dict(self.HOME))
        # Path comparison is canonical: a trailing separator is the same root.
        validate_native_roots("native", dict(matching, BRIDGE_SESSIONS_DIR=root + "/"),
                              dict(self.HOME))
        with self.assertRaises(ValueError):
            validate_native_roots("native", dict(matching, BRIDGE_SESSIONS_DIR="/elsewhere/polytoken"),
                                  dict(self.HOME))
        disabled = dict(matching, POLYTOKEN_BRIDGE_ENABLE="0", BRIDGE_SESSIONS_DIR="/elsewhere/polytoken")
        validate_native_roots("native", disabled, dict(self.HOME))
        unconfigured = dict(self.HOME, POLYTOKEN_BRIDGE_ENABLE="1")
        validate_native_roots("native", unconfigured, dict(self.HOME))
        inherited = dict(self.HOME, POLYTOKEN_BRIDGE_ENABLE="1",
                         BRIDGE_SESSIONS_DIR="/elsewhere/polytoken")
        with self.assertRaises(ValueError):
            validate_native_roots("native", dict(self.HOME), inherited)

    def test_connector_config_root_must_match_when_enabled(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(os.path.realpath(raw))
            home = base / "home"
            config = home / ".config" / "polytoken" / "discord-bridge" / "connector.json"
            config.parent.mkdir(mode=0o700, parents=True)
            data_root = str(home / ".local" / "share" / "polytoken")

            def write_connector(root):
                config.write_text(json.dumps({"sessions_dir": root}))
                os.chmod(config, 0o600)

            enabled = {"HOME": str(home), "POLYTOKEN_BRIDGE_ENABLE": "1"}
            listing = {"HOME": str(home)}
            # No connector configuration yet: fail open for connector compatibility.
            validate_native_roots("native", enabled, listing)
            write_connector(data_root)
            validate_native_roots("native", enabled, listing)
            write_connector("/elsewhere/polytoken")
            with self.assertRaises(ValueError):
                validate_native_roots("native", enabled, listing)
            # An explicit override replaces the default location.
            override = base / "other-connector.json"
            override.write_text(json.dumps({"sessions_dir": data_root}))
            os.chmod(override, 0o600)
            validate_native_roots("native", dict(enabled, BRIDGE_CONNECTOR_CONFIG=str(override)), listing)
            # An unreadable or unparseable configuration still fails open.
            config.write_text("{not json")
            validate_native_roots("native", enabled, listing)

    def test_unusable_connector_config_fails_open_without_blocking_or_content(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(os.path.realpath(raw))
            enabled = {"HOME": str(base), "POLYTOKEN_BRIDGE_ENABLE": "1"}
            listing = {"HOME": str(base)}
            config_dir = base / ".config" / "polytoken" / "discord-bridge"
            config_dir.mkdir(mode=0o700, parents=True)
            config = config_dir / "connector.json"

            def root_for(env):
                return bridge_connector_root(env, listing)

            # A FIFO must be rejected promptly, never block a read-only open.
            os.mkfifo(config, 0o600)
            self.assertIsNone(root_for(enabled))
            # An oversized regular file fails the bounded read without
            # allocating the whole content.
            config.unlink()
            config.write_bytes(b'{"sessions_dir": "/x"}' + b" " * (launchconfig.MAX_BYTES + 1))
            self.assertIsNone(root_for(enabled))
            # A symlinked location is unusable, not followed.
            config.unlink()
            (base / "real.json").write_text(json.dumps({"sessions_dir": "/elsewhere/polytoken"}))
            os.chmod(base / "real.json", 0o600)
            config.symlink_to(base / "real.json")
            self.assertIsNone(root_for(enabled))
            # A directory or group-readable file is unusable, not read.
            config.unlink()
            config.mkdir(mode=0o700)
            self.assertIsNone(root_for(enabled))
            config.rmdir()
            config.write_text(json.dumps({"sessions_dir": "/elsewhere/polytoken"}))
            os.chmod(config, 0o644)
            self.assertIsNone(root_for(enabled))

    def test_stale_connector_root_cannot_redirect_startup(self):
        root = "/home/operator/.local/share/polytoken"
        stale = dict(self.HOME, POLYTOKEN_BRIDGE_ENABLE="1",
                     POLYTOKEN_SESSIONS_DIR="/elsewhere/polytoken")
        with self.assertRaises(ValueError):
            validate_native_roots("native", dict(self.HOME), stale)
        # An explicit launch-environment value replaces the inherited one.
        validate_native_roots("native", dict(stale, POLYTOKEN_SESSIONS_DIR=root),
                              stale)
        # The variable is connector-owned: ignored while connectivity is off.
        validate_native_roots("native", dict(self.HOME, POLYTOKEN_SESSIONS_DIR="/elsewhere/polytoken"),
                              dict(self.HOME))

    def test_native_registry_follows_standard_data_locations(self):
        self.assertEqual(native_registry(self.HOME),
                         "/home/operator/.local/share/polytoken/sessions")
        self.assertEqual(native_registry(dict(self.HOME, XDG_DATA_HOME="/data")),
                         "/data/polytoken/sessions")
        self.assertIsNone(native_registry({}))


class DotenvTests(unittest.TestCase):
    def parse(self, text):
        return parse_dotenv(text, "test.env")

    def test_literal_forms_and_comments(self):
        self.assertEqual(self.parse(
            "# comment\n\nPLAIN=value\nQUOTED='lit $(x) ${y} `z' \n"
            'DQ="a\\tb \\"q\\" \\\\ \\n"\nSPACED  =  trimmed\nEMPTY=\n'
            'DOLLAR=$literal\n'), {
            "PLAIN": "value", "QUOTED": "lit $(x) ${y} `z",
            "DQ": "a\tb \"q\" \\ \n", "SPACED": "trimmed", "EMPTY": "",
            "DOLLAR": "$literal"})

    def test_rejections(self):
        cases = (
            "NOSEPARATOR\n", "1BAD=x\n", "export KEY=x\n", "A=1\nA=2\n",
            "A='unterminated\n", "A='has'quote'\n", 'A="unterminated\n',
            'A="bad\\escape"\n', "A=\"dangling\\\"\n", 'A="inner"quote"\n',
            "A=$(command)\n", "A=${expand}\n", "A=`backtick`\n", 'A="$(x)"\n',
            'A="a" trailing\n', "A = 1  \nB=2\nA=3\n")
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    self.parse(text)

    def test_error_messages_carry_no_values(self):
        with self.assertRaises(ValueError) as caught:
            self.parse(f"TOKEN={SECRET}\nBROKEN LINE\n")
        self.assertNotIn(SECRET, str(caught.exception))


class SecureReadTests(unittest.TestCase):
    def setUp(self):
        # The walk starts at /, so test homes must be symlink-free real paths.
        home = Path(tempfile.mkdtemp(prefix="herdr-env-"))
        self.home = Path(os.path.realpath(home))
        self.environ = patch.dict(os.environ, {"HOME": str(self.home)})
        self.environ.start()
        self.addCleanup(self.environ.stop)
        import shutil
        self.addCleanup(shutil.rmtree, self.home, True)

    def write_env(self, relative, content=b"NAME=value\n", mode=0o600):
        path = self.home / relative
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_bytes(content)
        os.chmod(path, mode)
        return path

    def read(self, relative):
        return read_environment_file("~/" + relative)

    def test_reads_owner_only_file_through_tilde_path(self):
        self.write_env("env/secrets.env", b"TOKEN=abc\n")
        self.assertEqual(self.read("env/secrets.env"), {"TOKEN": "abc"})
        # A real (symlink-free) absolute path walks strictly from /.
        real = self.write_env("env/real.env", b"OTHER=1\n").resolve()
        self.assertEqual(read_environment_file(str(real)), {"OTHER": "1"})

    def test_symlinked_components_are_rejected(self):
        (self.home / "env").mkdir(mode=0o700)
        target = self.write_env("real.env")
        link = self.home / "env" / "link.env"
        link.symlink_to(target)
        with self.assertRaises(ValueError):
            self.read("env/link.env")
        self.assertTrue(target.read_bytes().startswith(b"NAME="))
        realdir = self.home / "realdir"
        realdir.mkdir(mode=0o700)
        (realdir / "inner.env").write_bytes(b"A=1\n")
        os.chmod(realdir / "inner.env", 0o600)
        (self.home / "env" / "dirlink").symlink_to(realdir, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.read("env/dirlink/inner.env")

    def test_parent_directory_escape_is_rejected(self):
        with self.assertRaises(ValueError):
            self.read("env/../outside.env")

    def test_permission_and_type_requirements(self):
        self.write_env("env/group.env", mode=0o640)
        with self.assertRaises(ValueError):
            self.read("env/group.env")
        self.write_env("env/other.env", mode=0o604)
        with self.assertRaises(ValueError):
            self.read("env/other.env")
        (self.home / "env" / "directory.env").mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            self.read("env/directory.env")

    def test_ownership_must_match_the_current_user(self):
        self.write_env("env/foreign.env")
        with patch("os.geteuid", return_value=os.geteuid() + 1):
            with self.assertRaises(ValueError):
                self.read("env/foreign.env")

    def test_bounded_reads_and_nul_rejection(self):
        self.write_env("env/large.env", b"A=1\n" * 20000)
        with self.assertRaises(ValueError):
            self.read("env/large.env")
        self.write_env("env/nul.env", b"A=1\0\n")
        with self.assertRaises(ValueError):
            self.read("env/nul.env")

    def test_missing_file_reports_the_error(self):
        with self.assertRaises(OSError):
            self.read("env/missing.env")

    def test_symlinked_home_is_rejected(self):
        real = self.home
        (real / "homefile.env").write_bytes(b"A=1\n")
        os.chmod(real / "homefile.env", 0o600)
        link = self.home.parent / (self.home.name + "-link")
        link.symlink_to(real, target_is_directory=True)
        self.addCleanup(link.unlink)
        with patch.dict(os.environ, {"HOME": str(link)}):
            with self.assertRaises(ValueError):
                read_environment_file("~/homefile.env")
        # The same file through its real path is readable.
        self.assertEqual(read_environment_file(str(real / "homefile.env")), {"A": "1"})

    def test_symlinked_config_paths_fail_closed_when_explicit_and_default_when_not(self):
        real = self.home / "cfgreal"
        real.mkdir(mode=0o700)
        (real / "launch.json").write_text('{"storage": {"mode": "native"}}')
        os.chmod(real / "launch.json", 0o600)
        self.assertEqual(load(str(real / "launch.json")).storage_mode, "native")
        self.assertEqual(load(str(self.home / "absent" / "launch.json")),
                         launchconfig.UNCONFIGURED)
        link = self.home / "cfglink"
        link.symlink_to(real, target_is_directory=True)
        # An explicit selection through a symlink is an operator error.
        with self.assertRaises(ValueError):
            load(str(link / "launch.json"))
        with patch.dict(os.environ, {"POLYTOKEN_HERDR_LAUNCH_CONFIG": str(link / "launch.json")}):
            with self.assertRaises(ValueError):
                load()
        # The unselected default location stays fail-safe (disposable defaults).
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(link)}):
            self.assertEqual(load(), launchconfig.UNCONFIGURED)

    def test_relative_env_path_ancestors_are_walked_strictly(self):
        base = self.home / "cfgreal"
        (base / "sub").mkdir(mode=0o700, parents=True)
        secret = base / "sub" / "rel.env"
        secret.write_bytes(b"A=1\n")
        os.chmod(secret, 0o600)
        self.assertEqual(read_environment_file("sub/rel.env", base=str(base)), {"A": "1"})
        outside = self.home / "outside"
        outside.mkdir(mode=0o700)
        (base / "sublink").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            read_environment_file("sublink/rel.env", base=str(base))

    def test_fifo_is_rejected_without_blocking(self):
        self.write_env("env/placeholder.env")
        fifo = self.home / "env" / "pipe.env"
        os.mkfifo(fifo, 0o600)
        with self.assertRaises(ValueError):
            self.read("env/pipe.env")

    def test_reserved_names_from_dotenv_files_are_rejected(self):
        self.write_env("env/reserved.env", b"HERDR_ENV=1\n")
        with self.assertRaises(ValueError) as caught:
            self.read("env/reserved.env")
        self.assertIn("HERDR_ENV", str(caught.exception))
        self.assertNotIn("1", str(caught.exception).split("variable")[-1])

    def test_invalid_utf8_is_reported_without_content(self):
        self.write_env("env/binary.env", b"A=1\n\xff\xfe\n")
        with self.assertRaises(ValueError) as caught:
            self.read("env/binary.env")
        self.assertNotIn(b"\xff".decode("latin-1"), str(caught.exception))


class MergeTests(unittest.TestCase):
    def write_file(self, root, name, text):
        path = Path(root) / name
        path.write_text(text)
        os.chmod(path, 0o600)
        return "~/" + name

    def test_precedence_inherited_then_files_then_literals(self):
        home = Path(os.path.realpath(tempfile.mkdtemp(prefix="herdr-merge-")))
        self.environ = patch.dict(os.environ, {"HOME": str(home)})
        self.environ.start()
        self.addCleanup(self.environ.stop)
        import shutil
        self.addCleanup(shutil.rmtree, home, True)
        first = self.write_file(home, "first.env", "A=from-first\nB=from-first\n")
        second = self.write_file(home, "second.env", "B=from-second\n")
        config = LaunchConfig(home, "native", None, {"A": "literal", "C": "literal"},
                              (first, second))
        merged = merged_environment(config, {"B": "inherited", "D": "inherited"})
        self.assertEqual(merged, {"A": "literal", "B": "from-second",
                                  "C": "literal", "D": "inherited"})

    def test_file_values_never_reach_error_output(self):
        home = Path(os.path.realpath(tempfile.mkdtemp(prefix="herdr-merge-")))
        self.environ = patch.dict(os.environ, {"HOME": str(home)})
        self.environ.start()
        self.addCleanup(self.environ.stop)
        import shutil
        self.addCleanup(shutil.rmtree, home, True)
        broken = self.write_file(home, "broken.env", f"TOKEN={SECRET}\nbroken line\n")
        config = LaunchConfig(home, "native", None, {}, (broken,))
        with self.assertRaises(ValueError) as caught:
            merged_environment(config, {})
        self.assertNotIn(SECRET, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
