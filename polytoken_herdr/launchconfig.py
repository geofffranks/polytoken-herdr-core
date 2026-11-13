"""Operator launch configuration: storage selection and literal launch environment.

The configuration file is optional JSON. When it is absent, launches keep the
historical disposable behavior. The format:

    {
      "storage": {"mode": "disposable" | "native" | "explicit",
                  "sessions_dir": "/absolute/caller/owned/sessions"},
      "environment": {"NAME": "literal value"},
      "environment_files": ["~/owner-only/directory/file.env"]
    }

- ``storage.mode`` defaults to ``disposable`` (the adapter-owned temporary
  registry, cleaned after its scoped reap). ``native`` omits the CLI registry
  so Polytoken uses its retained native registry. ``explicit`` passes a
  caller-owned registry that this adapter never reaps or deletes.
- ``environment`` values are literal data. ``environment_files`` are strict
  dotenv files read as data, never sourced; later sources override earlier
  ones, and both override the inherited process environment. Adapter- and
  terminal-owned variable names are rejected so exact execution keeps working.
- No credential values belong in this file; they live in the owner-only
  environment files.
"""
# pattern: Functional Core (pure parsing/validation; file access is bounded I/O)
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path, PurePath

CONFIG_DIRECTORY = "polytoken-herdr"
CONFIG_NAME = "launch.json"
CONFIG_ENV = "POLYTOKEN_HERDR_LAUNCH_CONFIG"
MAX_BYTES = 65536
MODES = ("disposable", "native", "explicit")
KEY_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Names this adapter and the terminal set per launch for exact execution.
RESERVED_ENV = ("HERDR_ENV", "HERDR_PANE_ID", "HC_TERMINAL_ID",
                "POLYTOKEN_HERDR_REPORTER", "POLYTOKEN_HERDR_SESSIONS_DIR")
ESCAPES = {"\\": "\\", '"': '"', "n": "\n", "t": "\t", "r": "\r"}


@dataclass(frozen=True)
class LaunchConfig:
    path: str | None
    storage_mode: str
    sessions_dir: str | None
    environment: dict[str, str]
    environment_files: tuple[str, ...]


UNCONFIGURED = LaunchConfig(None, "disposable", None, {}, ())


def config_path():
    """Locate the operator configuration without reading its contents."""
    override = os.environ.get(CONFIG_ENV)
    if override:
        return Path(os.path.expanduser(override))
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config")
    return Path(os.path.expanduser(base)) / CONFIG_DIRECTORY / CONFIG_NAME


def native_data_root(env):
    """Derive Polytoken's native data root from standard environment data.

    The native data root is ``(XDG_DATA_HOME or ~/.local/share)/polytoken``,
    with the CLI registry at ``<root>/sessions`` and metadata at
    ``<root>/sessions-v1``. Returns None when the environment provides no
    derivable root.
    """
    base = env.get("XDG_DATA_HOME")
    if not base:
        home = env.get("HOME")
        if not home:
            return None
        base = os.path.join(home, ".local", "share")
    return str(Path(os.path.expanduser(base)) / "polytoken")


def native_registry(env):
    root = native_data_root(env)
    return None if root is None else str(Path(root) / "sessions")


def _clean_root(value, name):
    """Validate one root variable's value; roots must be absolute and NUL-free."""
    if "\0" in value:
        raise ValueError(f"{name} may not contain NUL bytes")
    if not os.path.isabs(value):
        raise ValueError(f"{name} must be an absolute path")
    return value


def _canonical(path):
    return os.path.realpath(os.path.expanduser(path))


def bridge_connector_root(effective, inherited):
    """Read the Discord bridge connector's configured data root, or None.

    Reads ``BRIDGE_CONNECTOR_CONFIG`` or, by default,
    ``HOME/.config/polytoken/discord-bridge/connector.json`` through the same
    descriptor-relative no-follow reader used for environment files, with a
    bounded read. Per the established compatibility policy, a missing,
    unreadable, or otherwise unusable configuration fails open by returning
    None without exposing any content; an existing configuration naming a
    different root is a mismatch the caller rejects before launch.
    """
    override = effective.get("BRIDGE_CONNECTOR_CONFIG") or inherited.get("BRIDGE_CONNECTOR_CONFIG")
    home = effective.get("HOME") or inherited.get("HOME")
    if override:
        path = os.path.expanduser(override)
    elif home:
        path = str(Path(home) / ".config" / "polytoken" / "discord-bridge" / "connector.json")
    else:
        return None
    try:
        document = json.loads(_decode(_read_secure(path), path))
    except (OSError, ValueError):
        return None
    if not isinstance(document, dict):
        return None
    root = document.get("sessions_dir")
    if not isinstance(root, str) or not root or "\0" in root:
        return None
    return root


def validate_native_roots(mode, effective, inherited):
    """Reject a native launch whose data root would not match its listing roots.

    The native root must be identical in the effective launch environment and
    the inherited (listing) environment. When Discord connectivity is on, the
    bridge registry variable, the connector configuration file, and the
    connector data-root variable must all select the same root, so a stale
    inherited value cannot redirect connector startup away from the selected
    native store. Errors name the variables involved and never print values.
    """
    if mode != "native":
        return
    for name in ("HOME", "XDG_DATA_HOME"):
        for env in (effective, inherited):
            value = env.get(name)
            if value:
                _clean_root(value, name)
    effective_root = native_data_root(effective)
    inherited_root = native_data_root(inherited)
    if effective_root is None or inherited_root is None:
        raise ValueError("native storage needs HOME or XDG_DATA_HOME in both the "
                         "launch and listing environments to identify one native root")
    if _canonical(effective_root) != _canonical(inherited_root):
        raise ValueError("native storage rejected: HOME/XDG_DATA_HOME in the launch "
                         "environment select a different native data root than the "
                         "listing environment")
    selected = effective.get("POLYTOKEN_BRIDGE_ENABLE")
    if selected is None:
        selected = inherited.get("POLYTOKEN_BRIDGE_ENABLE", "")
    if selected in ("", "0"):
        return
    root = _canonical(effective_root)
    registry = effective.get("BRIDGE_SESSIONS_DIR") or inherited.get("BRIDGE_SESSIONS_DIR")
    if registry:
        _clean_root(registry, "BRIDGE_SESSIONS_DIR")
        if _canonical(registry) != root:
            raise ValueError("native storage rejected: BRIDGE_SESSIONS_DIR selects a "
                             "different native data root than the launch environment")
    configured = bridge_connector_root(effective, inherited)
    if configured is not None and _canonical(configured) != root:
        raise ValueError("native storage rejected: the Discord bridge connector "
                         "configuration selects a different native data root than the "
                         "launch environment")
    connector_root = effective.get("POLYTOKEN_SESSIONS_DIR") or inherited.get("POLYTOKEN_SESSIONS_DIR")
    if connector_root:
        _clean_root(connector_root, "POLYTOKEN_SESSIONS_DIR")
        if _canonical(connector_root) != root:
            raise ValueError("native storage rejected: POLYTOKEN_SESSIONS_DIR selects a "
                             "different native data root than the launch environment")


def resolve_selection(sessions, storage, config, resume=False):
    """Apply the explicit CLI storage selection over configured defaults.

    Returns (mode, registry_or_None). CLI selections win; a disposable and an
    explicit registry selected together fail instead of creating ambiguous
    cleanup ownership. A resume without an explicit registry always keeps
    native semantics, whatever the configuration selects for new sessions.
    """
    if sessions is not None and not sessions:
        raise ValueError("an explicit sessions directory may not be empty")
    if sessions:
        if storage == "disposable":
            raise ValueError("disposable storage cannot also select a caller-owned registry")
        return "explicit", str(Path(os.path.expanduser(sessions)).resolve())
    if storage == "disposable":
        if resume:
            raise ValueError("disposable storage cannot resume a stored session")
        return "disposable", None
    if storage == "explicit":
        if config.storage_mode == "explicit" and config.sessions_dir:
            return "explicit", config.sessions_dir
        raise ValueError("explicit storage needs --sessions-dir or a configured sessions directory")
    if storage == "native" or resume:
        return "native", None
    if config.storage_mode == "native":
        return "native", None
    if config.storage_mode == "explicit":
        return "explicit", config.sessions_dir
    return "disposable", None


def merged_environment(config, base):
    """Merge the launch environment over an inherited copy.

    Precedence: inherited process environment, then configured environment
    files in declaration order, then configured literal values. Unrelated
    inherited variables are preserved.
    """
    env = dict(base)
    for path in config.environment_files:
        env.update(read_environment_file(path))
    env.update(config.environment)
    return env


# --- strict literal dotenv -------------------------------------------------

def _reject_shell_constructs(value, source, number):
    for marker in ("$(", "${", "`"):
        if marker in value:
            raise ValueError(f"{source}:{number}: shell constructs are not supported")


def _double_quoted(value, source, number):
    if len(value) < 2 or not value.endswith('"'):
        raise ValueError(f"{source}:{number}: unterminated double-quoted value")
    body = value[1:-1]
    output = []
    index = 0
    while index < len(body):
        character = body[index]
        if character == "\\":
            if index + 1 >= len(body) or body[index + 1] not in ESCAPES:
                raise ValueError(f"{source}:{number}: unsupported escape sequence")
            output.append(ESCAPES[body[index + 1]])
            index += 2
            continue
        if character == '"':
            raise ValueError(f"{source}:{number}: quote inside a double-quoted value")
        output.append(character)
        index += 1
    text = "".join(output)
    _reject_shell_constructs(text, source, number)
    return text


def parse_dotenv(text, source):
    """Parse strict literal assignments; never evaluate or source anything.

    Supported: blank lines, ``#`` comments, ``KEY=value``, single-quoted
    (fully literal) and double-quoted values with ``\\\\ `` ``\\"`` ``\\n``
    ``\\t`` ``\\r`` escapes. Rejected: duplicate keys within the file, NULs,
    ``export`` prefixes, parent components and shell constructs.
    """
    values = {}
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        name, separator, value = stripped.partition("=")
        if not separator:
            raise ValueError(f"{source}:{number}: expected KEY=VALUE")
        name = name.strip()
        if not KEY_PATTERN.fullmatch(name):
            raise ValueError(f"{source}:{number}: unsupported key syntax")
        if name in values:
            raise ValueError(f"{source}:{number}: duplicate key {name}")
        if value.startswith('"'):
            values[name] = _double_quoted(value, source, number)
        elif value.startswith("'"):
            if len(value) < 2 or not value.endswith("'") or "'" in value[1:-1]:
                raise ValueError(f"{source}:{number}: unterminated single-quoted value")
            values[name] = value[1:-1]
        else:
            value = value.strip()
            _reject_shell_constructs(value, source, number)
            values[name] = value
    return values


# --- bounded, no-follow file access -----------------------------------------

def _split_components(path):
    components = [part for part in path.parts[1:] if part not in ("", ".")]
    if not components:
        raise ValueError("environment file path has no components below /")
    if ".." in components:
        raise ValueError("environment file paths may not contain parent components")
    return components


def _walk(components, base_fd):
    """Open each component O_NOFOLLOW relative to the previous descriptor.

    Returns the full descriptor chain; the final entry identifies the opened
    file exactly as walked, so validation and reading share one identity.
    The final component opens non-blocking so a FIFO cannot block a read-only
    open before the regular-file check rejects it.
    """
    chain = []
    fd = base_fd
    try:
        for index, name in enumerate(components):
            info = os.lstat(name, dir_fd=fd)
            if stat.S_ISLNK(info.st_mode):
                raise ValueError(f"path components may not be symlinks: {name}")
            flags = os.O_RDONLY | os.O_NOFOLLOW
            if index < len(components) - 1:
                flags |= os.O_DIRECTORY
            else:
                flags |= os.O_NONBLOCK
            fd = os.open(name, flags, dir_fd=fd)
            chain.append(fd)
    except BaseException:
        for item in chain:
            os.close(item)
        raise
    return chain


def _validate_regular_file(fd, source):
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{source}: not a regular file")
    if info.st_uid != os.geteuid():
        raise ValueError(f"{source}: not owned by the current user")
    if info.st_mode & 0o077:
        raise ValueError(f"{source}: group/other permissions are not allowed; use owner-only (0600)")


def _read_bounded(fd, source):
    chunks = []
    total = 0
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_BYTES:
            raise ValueError(f"{source}: larger than the {MAX_BYTES} byte limit")
        chunks.append(chunk)
    data = b"".join(chunks)
    if b"\0" in data:
        raise ValueError(f"{source}: NUL bytes are not allowed")
    return data


def _decode(data, source):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{source}: not valid UTF-8") from None


def _open_root():
    return os.open("/", os.O_RDONLY | os.O_DIRECTORY)


def _resolve_path(raw, base=None):
    """Expand a configured path to an absolute path without touching the disk.

    ``~`` paths expand against HOME; relative paths resolve against the
    configuration file's directory. The caller walks the result from /
    without following symlinks; a symlinked HOME or ancestor directory is
    rejected, and paths through symlinked system directories (for example
    /tmp or /var on macOS) must use their real path.
    """
    text = os.path.expanduser(str(raw))
    if "\0" in text:
        raise ValueError("environment file paths may not contain NUL bytes")
    path = Path(text)
    if not path.is_absolute():
        if base is None:
            raise ValueError(f"environment file path must be absolute or start with ~: {raw}")
        path = Path(base) / path
    return path


def _components_for(raw, base=None):
    return _split_components(_resolve_path(raw, base))


def _read_secure(raw_path):
    """Read a bounded file through the descriptor-relative no-follow walk.

    Every component opens O_NOFOLLOW relative to the previous descriptor from
    /, the final component opens non-blocking, and the opened file must be a
    regular, current-user-owned, group/other-inaccessible file before the
    bounded read runs. Validation and reading share one opened identity.
    """
    components = _components_for(raw_path)
    root_fd = _open_root()
    try:
        chain = _walk(components, root_fd)
    finally:
        os.close(root_fd)
    try:
        _validate_regular_file(chain[-1], raw_path)
        return _read_bounded(chain[-1], raw_path)
    finally:
        for item in chain:
            os.close(item)


def read_environment_file(raw, base=None):
    """Securely read one strict dotenv file and return its assignments."""
    path = _resolve_path(raw, base)
    values = parse_dotenv(_decode(_read_secure(path), raw), raw)
    for name in values:
        if name in RESERVED_ENV:
            raise ValueError(f"{raw}: may not set the adapter-owned variable {name}")
    return values


# --- configuration loading ---------------------------------------------------

def _require_strings(value, field):
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ValueError(f'"{field}" must be an array of non-empty strings')


def _parse_storage(document):
    storage = document.get("storage")
    if storage is None:
        return "disposable", None
    if not isinstance(storage, dict) or set(storage) - {"mode", "sessions_dir"}:
        raise ValueError('"storage" must be an object with only "mode" and "sessions_dir"')
    mode = storage.get("mode", "disposable")
    if mode not in MODES:
        raise ValueError('"storage.mode" must be one of ' + ", ".join(MODES))
    raw = storage.get("sessions_dir")
    if raw is None:
        if mode == "explicit":
            raise ValueError('storage mode "explicit" requires "sessions_dir"')
        return mode, None
    if not isinstance(raw, str) or not raw:
        raise ValueError('"storage.sessions_dir" must be a non-empty string')
    if "\0" in raw:
        raise ValueError('"storage.sessions_dir" may not contain NUL bytes')
    if mode != "explicit":
        raise ValueError(f'storage mode "{mode}" cannot also select a caller-owned registry')
    expanded = Path(os.path.expanduser(raw))
    if not expanded.is_absolute():
        raise ValueError('"storage.sessions_dir" must be absolute or start with ~')
    return mode, str(expanded)


def _parse_environment(document, directory):
    literals = document.get("environment", {})
    if not isinstance(literals, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in literals.items()):
        raise ValueError('"environment" must map names to string values')
    for name in literals:
        if not KEY_PATTERN.fullmatch(name):
            raise ValueError('"environment" keys must be valid environment variable names')
        if name in RESERVED_ENV:
            raise ValueError(f'"environment" may not set the adapter-owned variable {name}')
        if "\0" in literals[name]:
            raise ValueError('"environment" values may not contain NUL bytes')
    files = document.get("environment_files", [])
    _require_strings(files, "environment_files")
    resolved = []
    for item in files:
        expanded = Path(os.path.expanduser(item))
        if not expanded.is_absolute():
            if directory is None:
                raise ValueError(f"environment file path must be absolute or start with ~: {item}")
            expanded = directory / expanded
        resolved.append(str(expanded))
    return dict(literals), tuple(resolved)


def _reject_nul_strings(document):
    if isinstance(document, str):
        if "\0" in document:
            raise ValueError("NUL bytes are not allowed in the configuration")
    elif isinstance(document, dict):
        for key, value in document.items():
            _reject_nul_strings(key)
            _reject_nul_strings(value)
    elif isinstance(document, list):
        for item in document:
            _reject_nul_strings(item)


def _object_pairs(pairs):
    seen = set()
    for key, _ in pairs:
        if key in seen:
            raise ValueError("duplicate keys in a configuration object")
        seen.add(key)
    return dict(pairs)


def load(path=None):
    """Load the operator configuration; a missing file keeps disposable defaults.

    The file is opened by walking every path component from / without
    following symlinks, then validated and read through the same opened
    descriptor. Duplicate JSON keys, NUL bytes, and unsupported keys are
    rejected; error messages never quote configuration keys or values.
    """
    target = Path(path) if path else config_path()
    if not target.is_absolute():
        raise ValueError(f"the configuration path must be absolute: {target}")
    # A configuration only counts when it sits at a symlink-free real path.
    # An unreachable default location is treated as unconfigured; an
    # explicitly selected unreachable path is an operator error.
    explicit = path is not None or bool(os.environ.get(CONFIG_ENV))
    try:
        text = _decode(_read_secure(target), target)
    except FileNotFoundError:
        return UNCONFIGURED
    except ValueError:
        if explicit:
            raise
        return UNCONFIGURED
    try:
        document = json.loads(text, object_pairs_hook=_object_pairs)
        _reject_nul_strings(document)
    except ValueError as error:
        raise ValueError(f"{target}: invalid configuration JSON ({error})") from None
    if not isinstance(document, dict):
        raise ValueError(f"{target}: the configuration must contain an object")
    unknown = set(document) - {"storage", "environment", "environment_files"}
    if unknown:
        raise ValueError(f"{target}: unsupported configuration keys ({len(unknown)} present)")
    mode, sessions_dir = _parse_storage(document)
    literals, files = _parse_environment(document, target.parent)
    return LaunchConfig(str(target), mode, sessions_dir, literals, files)
