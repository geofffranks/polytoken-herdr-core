"""Serialize TUI output and the built-in reporter's fixed callback frames.

Single-owner stream: the proxy is its only writer. Status snapshots may be
coalesced while an escape sequence is incomplete; raw TUI bytes are preserved.
"""
# pattern: Imperative Shell
from .terminal_stream import ReporterStream
from .report import RELEASE_OUTPUT
import json
import subprocess


class SerializedOutput:
    def __init__(self, sink):
        self.sink = sink
        self.stream = ReporterStream()
        self.needs_cancel = False
        self.saved_title = None

    def start(self, env=None):
        """Capture the actual owning terminal's title before child output."""
        terminal = (env or {}).get("HC_TERMINAL_ID")
        if not terminal:
            return
        try:
            record = subprocess.run(["hc", "get", terminal, "--json"], env=env,
                                    capture_output=True, text=True, timeout=1, check=True)
            title = json.loads(record.stdout).get("title")
            if isinstance(title, str):
                self.saved_title = "".join(c for c in title[:4096] if ord(c) >= 32 and not 127 <= ord(c) <= 159)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass

    def _emit(self, data, bulk=False):
        if data:
            write = getattr(self.sink, "write_bulk", self.sink.write) if bulk else self.sink.write
            try:
                if self.needs_cancel:
                    write(b"\x18")
                write(data)
                self.sink.flush()
                self.needs_cancel = False
            except OSError:
                self.needs_cancel = True
                raise

    def feed(self, data):
        self._emit(self.stream.feed(data), bulk=True)

    def finish(self):
        incomplete = self.stream.mode != "text" or self.stream.utf8_remaining
        self.stream = ReporterStream()
        self._emit((b"\x18" if incomplete else b"") + RELEASE_OUTPUT
                   + (("\x1b]0;" + self.saved_title + "\x1b\\").encode() if self.saved_title is not None else b""))
        self.saved_title = None
