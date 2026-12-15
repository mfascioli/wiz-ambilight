#!/usr/bin/env python3
"""Portal ScreenCast helper (S4a-2): generic Wayland screen capture.

Run by `contrib/screen-analyzer.py` with the SYSTEM python — the portal
APIs live in PyGObject/GStreamer, which are not stdlib, so this helper
is a separate program (like the lux bridge) and the core stays
stdlib-only. Detection of a usable interpreter is the analyzer's job
(it probes `gi.require_version('Gst','1.0')` + a `pipewiresrc` element).

Gio/GStreamer flow (docs/screen-director.md §3.1):
CreateSession -> SelectSources (types=MONITOR, multiple=False,
cursor_mode=0, persist_mode=2, restore_token when one is stored) ->
Start -> OpenPipeWireRemote, subscribing to the portal Response signal
before every call. The first returned stream is captured through
`pipewiresrc fd=<fd> path=<node_id>` (legacy) or
`target-object=<pipewire-serial>` (v6 portals advertising a serial),
then `videoconvert ! videoscale ! videorate` into
`video/x-raw,format=RGB,width=320` and an appsink.

Wire protocol to the analyzer (stdout):
  one JSON header line {'w':int,'h':int,'format':'RGB'} + '\n', then
  exactly w*h*3 raw bytes, repeated per frame.
Fatal errors produce ONE json line on stderr — {'error': '...'} — and
exit 3; the analyzer surfaces them as invalid frames.

The `restore_token` is persisted in PORTAL_TOKEN_FILE (env passed by
the analyzer; default `<runtime>/portal-token.json` via the shared
paths.runtime_dir) with mode 0600, atomically replaced, and NEVER
logged, printed or passed in argv. When Start rejects a stored token,
the flow retries once without it (the compositor then shows its
picker) and the replacement token from the new Start response takes
its place.

No network: only the session D-Bus (local) and the PipeWire socket.
Stdlib imports are top-level so the pure token/framing helpers can be
unit-tested on hosts without gi; gi/Gst/Gio are imported lazily in
_run() only.
"""

import json
import os
import sys
import threading
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from paths import runtime_dir as shared_runtime_dir
except Exception:  # pragma: no cover - paths is importable in-repo
    shared_runtime_dir = None


# --------------------------------------------------------------------------
# Pure helpers (testable without gi/GStreamer)
# --------------------------------------------------------------------------

def token_file_path(env=None):
    """Restore-token file: $PORTAL_TOKEN_FILE or runtime/portal-token.json."""
    if env is None:
        env = os.environ
    configured = env.get("PORTAL_TOKEN_FILE")
    if configured:
        return Path(configured)
    if shared_runtime_dir is not None:
        try:
            return shared_runtime_dir() / "portal-token.json"
        except Exception:
            pass
    base = env.get("XDG_RUNTIME_DIR") or "/tmp"
    return Path(base) / "wiz-ambilight" / "portal-token.json"


def read_stored_token(path):
    """Stored restore token, or None (missing/corrupt never raises)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict):
        token = data.get("token") or data.get("restore_token")
        if isinstance(token, str) and token:
            return token
    return None


def write_stored_token(path, token) -> None:
    """Atomically store the token (mode 0600 on POSIX).

    The token is written to a sibling temp file and os.replace()d over
    the target, mirroring write_lux/write_payload. It is never printed.
    """
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    text = json.dumps({"token": token}, separators=(",", ":")) + "\n"
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        if os.name == "nt":
            with open(tmp, "w", encoding="utf-8") as handle:
                handle.write(text)
        else:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            # A pre-existing tmp may carry lax permissions from an older
            # writer; tighten it before the atomic replace (best-effort).
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def may_retry_without_token(stage, code, already_retried: bool) -> bool:
    """Retry without the stored token ONLY for Start + response code 2.

    Portal response codes: 0 success, 1 user-cancelled (the picker was
    dismissed — retrying would just re-prompt a user who said no),
    2 error (includes an invalid/expired restore_token). Timeouts carry
    code=None and never retry, at any stage; neither do failures from
    CreateSession/SelectSources/OpenPipeWireRemote. The caller only
    consults this when a token was actually used, and at most once.
    """
    return stage == "Start" and code == 2 and not already_retried


def choose_cursor_mode(available) -> int:
    """Cursor mode for SelectSources from AvailableCursorModes.

    Decision: always send an explicit cursor_mode VALUE (never omit
    the key) — 0 (hidden) when advertised, else the first advertised
    mode, else 0 when the property is missing/empty/unreadable.

    The portal property is a 'u' BITMASK (raw.unpack() yields an int,
    e.g. 3 or 7), not a list: an int is normalized at entry to the set
    bits among the defined modes 0,1,2. bool is an int subclass but is
    NOT a valid bitmask here: True/False are treated as invalid input
    and fall through to the empty-list default (0). Iteration is
    defensive: only real ints (non-bool) count as modes, so a stray
    string is never iterated character by character.
    """
    if isinstance(available, bool):
        return 0
    if isinstance(available, int):
        available = [m for m in (0, 1, 2) if available & (1 << m)]
    if not available:
        return 0
    modes = []
    try:
        iterator = iter(available)
    except TypeError:
        return 0
    for value in iterator:
        if isinstance(value, bool) or not isinstance(value, int):
            continue
        modes.append(int(value))
    if not modes:
        return 0
    return 0 if 0 in modes else modes[0]


def stream_source_description(node_id, props) -> str:
    """pipewiresrc source property for one portal stream.

    v6 portals advertise `pipewire-serial` in the stream properties and
    expect `target-object=<serial>`; legacy portals take the
    `path=<node_id>` of the stream node.
    """
    serial = props.get("pipewire-serial") if isinstance(props, dict) else None
    if serial is not None:
        return f"target-object={int(serial)}"
    return f"path={int(node_id)}"


def encode_frame(width, height, rgb: bytes) -> bytes:
    """One framed sample: JSON header line + exact RGB bytes."""
    if len(rgb) != width * height * 3:
        raise ValueError("frame size does not match header")
    header = json.dumps(
        {"w": int(width), "h": int(height), "format": "RGB"},
        separators=(",", ":")) + "\n"
    return header.encode("utf-8") + bytes(rgb)


def fatal(message) -> int:
    """One JSON error line on stderr; the analyzer exits frames invalid."""
    print(json.dumps({"error": str(message)[:300]}), file=sys.stderr, flush=True)
    return 3


# --------------------------------------------------------------------------
# Gio/GStreamer flow (system python only; unexecuted without gi)
# --------------------------------------------------------------------------

class _PortalFailure(Exception):
    """Portal call failure carrying its stage and numeric response code.

    `code` is the portal Response code (0 ok / 1 cancelled / 2 error)
    or None for local failures (timeouts, malformed results). The retry
    decision consumes these attributes, never the message text.
    """

    def __init__(self, message, stage=None, code=None):
        super().__init__(message)
        self.stage = stage
        self.code = code


class _PortalClient:
    """Serial portal calls: subscribe to Response BEFORE each call.

    Calls are strictly one-at-a-time, so the first Response arriving
    after a call belongs to it; the handle token just keeps request
    paths unique across the session.
    """

    DESKTOP = "org.freedesktop.portal.Desktop"
    SCREENCAST = "org.freedesktop.portal.ScreenCast"
    DESKTOP_PATH = "/org/freedesktop/portal/desktop"

    def __init__(self, Gio, GLib):
        self._Gio = Gio
        self._GLib = GLib
        self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._responses = []
        self._loop = None

    def _proxy(self, object_path):
        return self._Gio.DBusProxy.new_sync(
            self._bus, self._Gio.DBusProxyFlags.NONE, None,
            self.DESKTOP, object_path, self.SCREENCAST, None)

    def _on_signal(self, _proxy, _sender, signal_name, params):
        if signal_name != "Response":
            return
        try:
            code, results = params.unpack()
        except Exception:
            return
        self._responses.append((code, results if isinstance(results, dict) else {}))
        if self._loop is not None:
            self._loop.quit()

    def call(self, object_path, method, options, timeout_s=180):
        """One portal method call -> results dict (response 0), else raise."""
        Gio, GLib = self._Gio, self._GLib
        proxy = self._proxy(object_path)
        handler = proxy.connect("g-signal", self._on_signal)
        try:
            marker = len(self._responses)
            call_options = dict(options)
            call_options["handle_token"] = GLib.Variant(
                "s", "wza_" + uuid.uuid4().hex[:16])
            proxy.call_method_sync(
                method, GLib.Variant("(a{sv})", (call_options,)),
                Gio.DBusCallFlags.NONE, -1, None)
            loop = GLib.MainLoop()
            self._loop = loop
            GLib.timeout_add_seconds(timeout_s, lambda: (loop.quit(), False)[1])
            loop.run()
            self._loop = None
        finally:
            proxy.disconnect(handler)
        if len(self._responses) <= marker:
            raise _PortalFailure(
                f"{method}: timed out waiting for portal response",
                stage=method, code=None)
        code, results = self._responses[marker]
        if code != 0:
            raise _PortalFailure(
                f"{method} failed (portal response {code})",
                stage=method, code=code)
        return results

    def start_session(self, token):
        """CreateSession+SelectSources+Start -> (results of Start)."""
        session_token = "wza_session_" + uuid.uuid4().hex[:16]
        created = self.call(self.DESKTOP_PATH, "CreateSession", {
            "session_handle_token": self._GLib.Variant("s", session_token),
        })
        session_handle = created.get("session_handle")
        if not session_handle:
            raise _PortalFailure(
                "CreateSession returned no session_handle",
                stage="CreateSession", code=None)
        # Best-effort: advertise only cursor modes the portal supports.
        available_cursor_modes = None
        try:
            raw = self._proxy(self.DESKTOP_PATH).get_property(
                "AvailableCursorModes")
            available_cursor_modes = (
                raw.unpack() if hasattr(raw, "unpack") else raw)
        except Exception:
            available_cursor_modes = None
        select_options = {
            "types": self._GLib.Variant("u", 1),          # MONITOR
            "multiple": self._GLib.Variant("b", False),
            "cursor_mode": self._GLib.Variant(
                "u", choose_cursor_mode(available_cursor_modes)),
            "persist_mode": self._GLib.Variant("u", 2),   # activatable
        }
        if token:
            select_options["restore_token"] = self._GLib.Variant("s", token)
        self.call(session_handle, "SelectSources", select_options)
        return session_handle, self.call(session_handle, "Start", {})

    def open_pipewire_remote(self, session_handle):
        results = self.call(session_handle, "OpenPipeWireRemote", {})
        fd = results.get("fd")
        if fd is None:
            raise _PortalFailure("OpenPipeWireRemote returned no fd",
                                 stage="OpenPipeWireRemote", code=None)
        return int(fd)


def _run() -> int:
    try:
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gio, GLib, Gst
    except Exception as error:
        return fatal(f"PyGObject/GStreamer unavailable: {error}")
    Gst.init(None)

    token_path = token_file_path()
    stored_token = read_stored_token(token_path)
    try:
        client = _PortalClient(Gio, GLib)
    except Exception as error:
        # No session bus (SSH/sudo/out-of-session): the same fatal-JSON
        # contract as every other failure — never a traceback.
        return fatal(f"D-Bus session unavailable: {error}")

    session_handle = None
    started = None
    used_token = stored_token
    retried = False
    while True:
        try:
            session_handle, started = client.start_session(used_token)
            break
        except _PortalFailure as error:
            if used_token and may_retry_without_token(
                    error.stage, error.code, retried):
                # Start answered code 2 (error, e.g. invalid stored
                # token): retry once bare; the compositor picker will
                # ask the user, and the new Start response carries the
                # replacement token. User-cancel (1), timeouts (None)
                # and non-Start stages never reach this branch.
                retried = True
                used_token = None
                continue
            return fatal(str(error))
        except Exception as error:
            return fatal(f"portal session failed: {error}")

    new_token = started.get("restore_token") if isinstance(started, dict) else None
    if isinstance(new_token, str) and new_token:
        try:
            write_stored_token(token_path, new_token)
        except OSError as error:
            return fatal(f"cannot persist portal restore token: {error}")

    streams = started.get("streams") if isinstance(started, dict) else None
    if not streams:
        return fatal("portal Start returned no streams")
    node_id, props = streams[0][0], streams[0][1]
    try:
        fd = os.dup(client.open_pipewire_remote(session_handle))
    except _PortalFailure as error:
        return fatal(str(error))
    except Exception as error:
        return fatal(f"OpenPipeWireRemote failed: {error}")

    source = stream_source_description(node_id, props)
    description = (
        f"pipewiresrc fd={fd} {source} ! videoconvert ! videoscale ! "
        "videorate ! video/x-raw,format=RGB,width=320 ! "
        "appsink name=sink sync=false max-buffers=2 drop=true"
    )
    try:
        pipeline = Gst.parse_launch(description)
    except Exception as error:
        return fatal(f"pipeline construction failed: {error}")
    sink = pipeline.get_by_name("sink")
    if sink is None:
        return fatal("pipeline has no appsink")
    pipeline.set_state(Gst.State.PLAYING)

    errors = []
    bus = pipeline.get_bus()

    def pump():
        # Short pull timeouts + a non-blocking bus poll per iteration:
        # EOS/ERROR end the pump (fatal JSON + exit 3 via the caller)
        # instead of blocking forever on a dead pipeline. No bus watch
        # is needed while the pump thread owns the waiting
        # (MainLoop only ticks the error check below).
        while not errors:
            try:
                message = bus.poll(
                    Gst.MessageType.EOS | Gst.MessageType.ERROR, 0)
            except Exception as error:
                errors.append(f"pipeline bus poll failed: {error}")
                return
            if message is not None:
                if message.type == Gst.MessageType.ERROR:
                    try:
                        err, debug = message.parse_error()
                    except Exception:
                        err, debug = "pipeline error", ""
                    errors.append(f"pipeline error: {err} ({debug})")
                else:
                    errors.append("pipeline EOS (stream ended)")
                return
            try:
                sample = sink.emit("pull-sample", 500_000_000)  # 500 ms, ns
            except Exception as error:
                errors.append(f"pull-sample failed: {error}")
                return
            if sample is None:
                continue
            buffer = sample.get_buffer()
            caps = sample.get_caps()
            structure = caps.get_structure(0)
            width = int(structure.get_value("width"))
            height = int(structure.get_value("height"))
            ok, mapped = buffer.map(Gst.MapFlags.READ)
            if not ok:
                continue
            try:
                rgb = bytes(mapped.data)
            finally:
                buffer.unmap(mapped)
            try:
                sys.stdout.buffer.write(encode_frame(width, height, rgb))
                sys.stdout.buffer.flush()
            except (BrokenPipeError, ValueError) as error:
                errors.append(str(error))
                return

    thread = threading.Thread(target=pump, daemon=True)
    thread.start()
    try:
        loop = GLib.MainLoop()
        timer = GLib.timeout_add_seconds(
            1, lambda: (loop.quit(), False)[1] if errors else True)
        loop.run()
        GLib.source_remove(timer)
    except KeyboardInterrupt:
        pass
    finally:
        pipeline.set_state(Gst.State.NULL)
    return fatal(errors[0]) if errors else 0


def main() -> int:
    try:
        return _run()
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
