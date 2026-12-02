# SPDX-License-Identifier: GPL-2.0-only
"""Read-only X11 keymap snapshots and inert xmodmap table parsing.

Parsing is pure. The explicit provider invokes only read-only xmodmap queries
when called; it never reads key events or authorizes an input writer. X11-to-evdev
conversion follows the pinned source but remains outside an owning runtime.
"""

import hashlib
import math
import os
import re
import selectors
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from threading import Event, Lock
from time import monotonic
from typing import BinaryIO, Protocol, cast

from .source_identity import DeviceIdentity
from .x11_tapping import XINPUT_QUERY_TIMEOUT_MAX

_MAX_OUTPUT_BYTES = 65536
_MAX_KEYCODES = 256
_MAX_LEVELS = 8
_SYMBOL = re.compile(r"(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]+|0x[0-9A-Fa-f]{1,8})\Z")
_KEY_ROW = re.compile(r"keycode[ \t]+([0-9]{1,3})[ \t]*=[ \t]*(.*?)\Z")
_MODIFIER_ROW = re.compile(r"(shift|lock|control|mod[1-5])(?:[ \t]+(.*))?\Z")
_MODIFIER_KEY = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)[ \t]+\(0x([0-9A-Fa-f]{1,2})\)\Z")
_MODIFIER_NAMES = ("shift", "lock", "control", "mod1", "mod2", "mod3", "mod4", "mod5")


class X11KeymapError(ValueError):
    """An xmodmap keymap or modifier snapshot is malformed or out of bounds."""


@dataclass(frozen=True, slots=True)
class X11KeymapSnapshot:
    """Detached keysyms, X11 keycodes and modifier keycodes; no runtime identity."""

    _symbols: tuple[tuple[str, tuple[tuple[int, int], ...]], ...]
    _modifiers: tuple[tuple[str, tuple[int, ...]], ...]

    def keycodes_for(self, keysym: str) -> tuple[tuple[int, int], ...]:
        """Return sorted (X11 keycode, first matching level 0..3) candidates."""
        if type(keysym) is not str or not _SYMBOL.fullmatch(keysym):
            raise ValueError("keysym must be a bounded X11 keysym name")
        return next((values for name, values in self._symbols if name == keysym), ())

    def modifier_keycodes(self, modifier: str) -> tuple[int, ...]:
        """Return X11 keycodes listed for one core modifier class."""
        if type(modifier) is not str or modifier not in _MODIFIER_NAMES:
            raise ValueError("modifier must be one of the eight X11 core classes")
        return next((values for name, values in self._modifiers if name == modifier), ())

    def evdev_codes_for(self, keysym: str) -> tuple[int, ...] | None:
        """Resolve an X11 keysym to Linux EV_KEY codes using the pinned X11 rules.

        X11 keycodes are translated with the same `keycode - 8` convention as the
        pinned driver's X11 loader. Levels 1, 2 and 3 add its Shift_L, Alt_R, and
        Shift_L+Alt_R chords respectively. This is an inert mapping result, not
        proof that a selected driver lifetime owns the display or this map.
        """
        return self._resolve(keysym, ())

    def _resolve(self, keysym: str, resolving: tuple[str, ...]) -> tuple[int, ...] | None:
        if keysym in resolving:
            raise X11KeymapError("cyclic modifier mapping")
        candidates = self.keycodes_for(keysym)
        if not candidates:
            return None
        keycode, level = candidates[0]
        event_code = keycode - 8
        if not 1 <= event_code <= 767:
            raise X11KeymapError("X11 keycode does not map to a usable Linux EV_KEY")
        if level == 0:
            return (event_code,)

        modifiers = []
        if level in (1, 3):
            shift_codes = self.modifier_keycodes("shift")
            if not shift_codes:
                raise X11KeymapError("shift-level keysym has no core Shift modifier")
            shift_symbol = self._level_zero_symbol(shift_codes[0])
            shift = self._resolve(shift_symbol, resolving + (keysym,))
            if shift is None:
                raise X11KeymapError("core Shift modifier has no resolvable level-zero keysym")
            modifiers.extend(shift)
        if level in (2, 3):
            alt_gr = self._resolve("Alt_R", resolving + (keysym,))
            if alt_gr is None:
                raise X11KeymapError("level-three keysym has no resolvable Alt_R key")
            modifiers.extend(alt_gr)
        return (*modifiers, event_code)

    def _level_zero_symbol(self, keycode: int) -> str:
        names = [name for name, values in self._symbols
                 if any(candidate == keycode and level == 0 for candidate, level in values)]
        if len(names) != 1:
            raise X11KeymapError("modifier keycode must resolve to one level-zero keysym")
        return names[0]


def _decode_output(value: bytes, name: str) -> str:
    if type(value) is not bytes or len(value) > _MAX_OUTPUT_BYTES:
        raise X11KeymapError(f"{name} must be bounded bytes")
    try:
        text = value.decode("ascii", errors="strict")
    except UnicodeDecodeError as error:
        raise X11KeymapError(f"{name} must be ASCII") from error
    if any(ord(char) < 32 and char not in "\n\t" or ord(char) == 127 for char in text):
        raise X11KeymapError(f"{name} contains control characters")
    return text


def parse_xmodmap_snapshot(keymap_output: bytes, modifier_output: bytes) -> X11KeymapSnapshot:
    """Parse bounded ``xmodmap -pke`` and ``xmodmap -pm`` outputs.

    Each keycode contributes only the first occurrence of a keysym among levels
    zero through three, matching the pinned X11 loader's keycode-level lookup.
    Candidate order is ascending X11 keycode. Values are X11 keycodes, not evdev.
    """
    keymap_text = _decode_output(keymap_output, "keymap output")
    modifier_text = _decode_output(modifier_output, "modifier output")
    by_symbol: dict[str, list[tuple[int, int]]] = {}
    seen_keycodes = set()
    rows = 0
    for line in keymap_text.splitlines():
        if not line:
            continue
        match = _KEY_ROW.fullmatch(line)
        if match is None:
            raise X11KeymapError("malformed xmodmap keycode row")
        keycode = int(match.group(1))
        if not 8 <= keycode <= 255 or keycode in seen_keycodes:
            raise X11KeymapError("keycode must be unique and in 8..255")
        seen_keycodes.add(keycode)
        rows += 1
        symbols_text = match.group(2)
        symbols = symbols_text.split() if symbols_text else []
        if len(symbols) > _MAX_LEVELS or any(not _SYMBOL.fullmatch(symbol) for symbol in symbols):
            raise X11KeymapError("keysyms must be bounded valid names")
        for level, symbol in enumerate(symbols[:4]):
            if symbol == "NoSymbol":
                continue
            candidates = by_symbol.setdefault(symbol, [])
            if not any(code == keycode for code, _ in candidates):
                candidates.append((keycode, level))
        if rows > _MAX_KEYCODES:
            raise X11KeymapError("keymap contains too many keycode rows")
    if not rows:
        raise X11KeymapError("keymap contains no keycode rows")

    modifiers: dict[str, tuple[int, ...]] = {}
    for line in modifier_text.splitlines():
        if not line:
            continue
        if "up to 4 keys per modifier, (keycodes in parentheses):" in line:
            continue
        match = _MODIFIER_ROW.fullmatch(line)
        if match is None:
            raise X11KeymapError("malformed xmodmap modifier row")
        name, entries_text = match.groups()
        if name in modifiers:
            raise X11KeymapError("duplicate modifier class")
        codes = []
        if entries_text:
            for entry in entries_text.split(","):
                parsed = _MODIFIER_KEY.fullmatch(entry.strip())
                if parsed is None:
                    raise X11KeymapError("malformed modifier keycode entry")
                code = int(parsed.group(2), 16)
                if not 8 <= code <= 255 or code in codes:
                    raise X11KeymapError("modifier keycodes must be unique and in 8..255")
                codes.append(code)
            if len(codes) > 4:
                raise X11KeymapError("modifier class has more than four keycodes")
        modifiers[name] = tuple(codes)
    if set(modifiers) != set(_MODIFIER_NAMES):
        raise X11KeymapError("all eight X11 core modifier classes are required")

    symbols = tuple((name, tuple(sorted(values))) for name, values in sorted(by_symbol.items()))
    modifier_rows = tuple((name, modifiers[name]) for name in _MODIFIER_NAMES)
    return X11KeymapSnapshot(symbols, modifier_rows)


@dataclass(frozen=True, slots=True)
class X11RuntimeKeymapSnapshot:
    """Parsed X11 map tied to the caller's selected driver lifetime and generation."""

    instance: str
    lifetime: str
    keyboard: DeviceIdentity
    display: str
    generation: int
    fingerprint: str
    keymap: X11KeymapSnapshot
    captured_at: float


class _ObserverProcess(Protocol):
    stdin: BinaryIO | None
    stdout: BinaryIO | None

    def poll(self) -> int | None: ...

    def wait(self, timeout: float | None = None) -> int: ...

    def kill(self) -> None: ...


class X11MappingNotifyListener:
    """Own an isolated observer process for core and XKB map notifications.

    The child selects only ``XkbMapNotify`` in addition to accepting the core
    ``MappingNotify`` broadcast. It subscribes to no keypress, state, control, LED
    or window events. Xlib can terminate a process on display I/O loss, so the
    protocol listener is isolated from the driver. It reports fixed markers only;
    snapshots remain separate and must be retired if this listener fails.
    """

    _MODULE = "integrations.numberpad.x11_keymap_listener"
    _MAX_MESSAGE = 16
    _MAX_BUFFER = 64

    def __init__(self, display: str, *, spawn=None):
        if (type(display) is not str or not display or len(display) > 256
                or not display.isprintable() or any(char.isspace() for char in display)):
            raise ValueError("one explicit printable X11 display name required")
        if spawn is not None and not callable(spawn):
            raise TypeError("X11 observer process factory must be callable")
        self._display = display
        self._spawn: Callable[..., _ObserverProcess] = cast(
            Callable[..., _ObserverProcess], subprocess.Popen if spawn is None else spawn)
        self._process: _ObserverProcess | None = None
        self._selector: selectors.BaseSelector | None = None
        self._buffer = bytearray()
        self._started = False
        self._closed = False

    def start(self, *, timeout: float = 1.0) -> None:
        """Start the isolated listener and require its fixed READY handshake."""
        self._validate_timeout(timeout)
        if self._started or self._closed:
            raise X11KeymapError("X11 MappingNotify listener cannot be restarted")
        argv = (sys.executable, "-B", "-m", self._MODULE, "--display", self._display)
        env = dict(os.environ)
        env["LC_ALL"] = "C"
        process = self._spawn(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            shell=False, close_fds=True, start_new_session=True, bufsize=0, env=env,
        )
        self._process = process
        try:
            if process.stdin is None or process.stdout is None:
                raise X11KeymapError("X11 observer pipes were not created")
            self._selector = selectors.DefaultSelector()
            os.set_blocking(process.stdout.fileno(), False)
            self._selector.register(process.stdout, selectors.EVENT_READ)
            message = self._read_message(monotonic() + float(timeout))
            if message != b"READY":
                raise X11KeymapError("X11 observer did not acknowledge READY")
            self._started = True
        finally:
            if not self._started:
                self.close()

    def wait_for_change(self, *, timeout: float = 0.25) -> bool:
        """Return on one keymap change, or false if the bounded wait expires."""
        self._validate_timeout(timeout)
        if not self._started or self._closed:
            raise X11KeymapError("X11 MappingNotify listener is not active")
        message = self._read_message(monotonic() + float(timeout), allow_timeout=True)
        if message is None:
            return False
        if message != b"MAPPING":
            raise X11KeymapError("X11 observer sent an unknown protocol marker")
        return True

    @staticmethod
    def _validate_timeout(timeout) -> None:
        if type(timeout) not in (int, float):
            raise ValueError("listener timeout must be a positive bounded number")
        try:
            valid = math.isfinite(timeout) and 0 < timeout <= XINPUT_QUERY_TIMEOUT_MAX
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError("listener timeout must be positive and within the X11 limit")

    def _read_message(self, deadline: float, *, allow_timeout: bool = False) -> bytes | None:
        process, selector = self._process, self._selector
        if process is None or selector is None or process.stdout is None:
            raise X11KeymapError("X11 observer process is not available")
        while True:
            separator = self._buffer.find(b"\n")
            if separator >= 0:
                if separator > self._MAX_MESSAGE:
                    raise X11KeymapError("X11 observer protocol marker is oversized")
                message = bytes(self._buffer[:separator])
                del self._buffer[:separator + 1]
                return message
            if len(self._buffer) > self._MAX_MESSAGE:
                raise X11KeymapError("X11 observer protocol buffer is oversized")
            if process.poll() is not None:
                raise X11KeymapError("X11 observer process exited")
            remaining = deadline - monotonic()
            if remaining <= 0:
                if allow_timeout:
                    return None
                raise X11KeymapError("X11 observer startup timed out")
            ready = selector.select(remaining)
            if not ready:
                if allow_timeout:
                    return None
                raise X11KeymapError("X11 observer startup timed out")
            chunk = os.read(process.stdout.fileno(), self._MAX_BUFFER + 1 - len(self._buffer))
            if not chunk:
                raise X11KeymapError("X11 observer closed its protocol stream")
            self._buffer.extend(chunk)
            if len(self._buffer) > self._MAX_BUFFER:
                raise X11KeymapError("X11 observer protocol buffer is oversized")

    def close(self) -> None:
        """Stop the child and release owned pipes; no display mutation is issued."""
        if self._closed:
            return
        self._closed = True
        process = self._process
        if process is None:
            return
        if process.stdin is not None:
            try:
                process.stdin.write(b"Q")
                process.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
        try:
            process.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=1.0)
        finally:
            if process.stdin is not None:
                process.stdin.close()
            if process.stdout is not None:
                process.stdout.close()
            if self._selector is not None:
                self._selector.close()


class X11KeymapSnapshotProvider:
    """Bounded read-only xmodmap capture with consistency and content generations.

    This provider is inert until called and never reads input events. It queries
    key and modifier maps twice and refuses if either changes during collection.
    The caller-supplied identity binds evidence to its selected runtime only; it
    does not authenticate the X server or provide MappingNotify notifications.
    """

    _COMMAND = "/usr/bin/xmodmap"
    _MAX_QUERY_BYTES = 65536
    _MAX_TIMEOUT = XINPUT_QUERY_TIMEOUT_MAX
    _QUERY_SEQUENCE = (("-pke",), ("-pm",), ("-pm",), ("-pke",))

    def __init__(self, identity, keyboard: DeviceIdentity, *, display: str,
                 runner=None, clock: Callable[[], float] = monotonic):
        if (type(identity) is not tuple or len(identity) != 2
                or any(type(value) is not str or not value for value in identity)):
            raise ValueError("explicit runtime instance/lifetime required")
        if type(keyboard) is not DeviceIdentity:
            raise TypeError("selected keyboard DeviceIdentity required")
        if (type(display) is not str or not display or len(display) > 256
                or not display.isprintable() or any(char.isspace() for char in display)):
            raise ValueError("one explicit printable X11 display name required")
        if not callable(clock):
            raise TypeError("trusted monotonic clock required")
        if runner is not None and not callable(runner):
            raise TypeError("bounded xmodmap runner required")
        self._identity = identity
        self._keyboard = keyboard
        self._display = display
        self._runner = self._run_xmodmap if runner is None else runner
        self._clock = clock
        self._lock = Lock()
        self._closing = Event()
        self._generation = 0
        self._fingerprint = None

    @classmethod
    def _run_xmodmap(cls, argv, *, timeout: float, max_output_bytes: int):
        if not argv or argv[0] != cls._COMMAND:
            raise X11KeymapError("only the pinned xmodmap executable may be invoked")
        env = dict(os.environ)
        env["LC_ALL"] = "C"
        deadline = monotonic() + timeout
        process = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            shell=False, close_fds=True, bufsize=0, env=env,
        )
        stdout, stderr = process.stdout, process.stderr
        if stdout is None or stderr is None:
            process.kill()
            process.wait()
            raise X11KeymapError("xmodmap output pipes were not created")
        buffers = {"stdout": bytearray(), "stderr": bytearray()}
        total = 0
        finished = False
        try:
            with selectors.DefaultSelector() as selector:
                for name, stream in (("stdout", stdout), ("stderr", stderr)):
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, name)
                while selector.get_map():
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(argv, timeout)
                    for key, _events in selector.select(remaining):
                        available = max_output_bytes - total
                        try:
                            chunk = os.read(key.fd, min(8192, available + 1))
                        except BlockingIOError:
                            continue
                        if not chunk:
                            selector.unregister(key.fileobj)
                        elif len(chunk) > available:
                            raise X11KeymapError("xmodmap output exceeds the bounded query size")
                        else:
                            buffers[key.data].extend(chunk)
                            total += len(chunk)
                process.wait(timeout=max(0.0, deadline - monotonic()))
            finished = True
        finally:
            if not finished:
                try:
                    process.kill()
                except OSError:
                    pass
                try:
                    process.wait(timeout=1.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            stdout.close()
            stderr.close()
        return subprocess.CompletedProcess(
            argv, process.returncode, bytes(buffers["stdout"]), bytes(buffers["stderr"]),
        )

    def __call__(self, *, timeout: float = 1.0) -> X11RuntimeKeymapSnapshot:
        if type(timeout) not in (int, float):
            raise ValueError("timeout must be positive and within the X11 query limit")
        try:
            valid_timeout = math.isfinite(timeout) and 0 < timeout <= self._MAX_TIMEOUT
        except OverflowError:
            valid_timeout = False
        if not valid_timeout:
            raise ValueError("timeout must be positive and within the X11 query limit")
        if self._closing.is_set():
            raise X11KeymapError("X11 keymap provider is retired")
        deadline = monotonic() + float(timeout)
        if not self._lock.acquire(timeout=float(timeout)):
            raise X11KeymapError("another X11 keymap snapshot is in progress")
        try:
            if self._closing.is_set():
                raise X11KeymapError("X11 keymap provider is retired")
            outputs = []
            for options in self._QUERY_SEQUENCE:
                if self._closing.is_set():
                    raise X11KeymapError("X11 keymap provider was retired during capture")
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise X11KeymapError("X11 keymap snapshot deadline expired")
                argv = (self._COMMAND, "-display", self._display, *options)
                result = self._runner(
                    argv, timeout=remaining, max_output_bytes=self._MAX_QUERY_BYTES)
                outputs.append(self._validate_result(result, argv))
            if outputs[0] != outputs[3] or outputs[1] != outputs[2]:
                raise X11KeymapError("X11 key or modifier map changed during snapshot")
            keymap = parse_xmodmap_snapshot(outputs[0], outputs[1])
            fingerprint = hashlib.sha256(outputs[0] + b"\0" + outputs[1]).hexdigest()
            captured_at = self._clock()
            if type(captured_at) not in (int, float):
                raise ValueError("trusted clock returned a non-finite timestamp")
            try:
                valid_time = math.isfinite(captured_at)
            except OverflowError:
                valid_time = False
            if not valid_time:
                raise ValueError("trusted clock returned a non-finite timestamp")
            if self._closing.is_set():
                raise X11KeymapError("X11 keymap provider was retired before publication")
            if fingerprint != self._fingerprint:
                self._generation += 1
                self._fingerprint = fingerprint
            return X11RuntimeKeymapSnapshot(
                self._identity[0], self._identity[1], self._keyboard, self._display,
                self._generation, fingerprint, keymap, float(captured_at),
            )
        finally:
            self._lock.release()

    @classmethod
    def _validate_result(cls, result, argv) -> bytes:
        if (not isinstance(result, subprocess.CompletedProcess) or result.args != argv
                or type(result.returncode) is not int or type(result.stdout) is not bytes
                or type(result.stderr) is not bytes):
            raise X11KeymapError("runner must acknowledge exact argv and byte output")
        if len(result.stdout) + len(result.stderr) > cls._MAX_QUERY_BYTES:
            raise X11KeymapError("xmodmap output exceeds the bounded query size")
        if result.returncode != 0:
            raise X11KeymapError("xmodmap query failed")
        return result.stdout

    def close(self) -> None:
        """Stop admission and wait for an in-flight capture to retire or finish."""
        self._closing.set()
        if not self._lock.acquire(timeout=self._MAX_TIMEOUT + 1.0):
            raise X11KeymapError("timed out waiting for the X11 snapshot to retire")
        self._lock.release()


class _KeymapProvider(Protocol):
    _display: str
    _identity: tuple[str, str]
    _keyboard: DeviceIdentity

    def __call__(self, *, timeout: float = 1.0) -> X11RuntimeKeymapSnapshot: ...

    def close(self) -> None: ...


class _MappingListener(Protocol):
    _display: str

    def start(self, *, timeout: float = 1.0) -> None: ...

    def wait_for_change(self, *, timeout: float = 0.25) -> bool: ...

    def close(self) -> None: ...


class X11KeymapMonitor:
    """Pair an isolated MappingNotify listener with a generation snapshot source.

    A listener failure or snapshot inconsistency permanently retires both sides;
    there is no stale-map fallback. This composes observations only and does not
    quiesce contacts, replace an input resource, or claim driver readiness.
    """

    def __init__(self, provider: _KeymapProvider, listener: _MappingListener):
        if (not callable(provider) or not callable(getattr(provider, "close", None))
                or not all(callable(getattr(listener, name, None))
                           for name in ("start", "wait_for_change", "close"))
                or getattr(provider, "_display", None) != getattr(listener, "_display", None)):
            raise TypeError("matching X11 snapshot provider and MappingNotify listener required")
        self._provider: _KeymapProvider = provider
        self._listener: _MappingListener = listener
        self._current: X11RuntimeKeymapSnapshot | None = None
        self._started = self._closed = False

    @property
    def current(self) -> X11RuntimeKeymapSnapshot:
        if not self._started or self._closed or self._current is None:
            raise X11KeymapError("X11 keymap monitor has no active snapshot")
        return self._current

    def start(self, *, timeout: float = 1.0) -> X11RuntimeKeymapSnapshot:
        X11MappingNotifyListener._validate_timeout(timeout)
        if self._started or self._closed:
            raise X11KeymapError("X11 keymap monitor cannot be restarted")
        complete = False
        try:
            self._listener.start(timeout=timeout)
            snapshot = self._provider(timeout=timeout)
            self._validate_snapshot(snapshot, previous=None)
            self._current = snapshot
            self._started = True
            complete = True
            return snapshot
        finally:
            if not complete:
                self.close()

    def next_snapshot(self, *, timeout: float = 0.25) -> X11RuntimeKeymapSnapshot | None:
        X11MappingNotifyListener._validate_timeout(timeout)
        if not self._started or self._closed or self._current is None:
            raise X11KeymapError("X11 keymap monitor is not active")
        complete = False
        try:
            if not self._listener.wait_for_change(timeout=timeout):
                complete = True
                return None
            snapshot = self._provider(timeout=timeout)
            self._validate_snapshot(snapshot, previous=self._current)
            if snapshot.fingerprint == self._current.fingerprint:
                complete = True
                return None
            self._current = snapshot
            complete = True
            return snapshot
        finally:
            if not complete:
                self.close()

    def _validate_snapshot(self, snapshot: X11RuntimeKeymapSnapshot, *,
                            previous: X11RuntimeKeymapSnapshot | None) -> None:
        if type(snapshot) is not X11RuntimeKeymapSnapshot:
            raise X11KeymapError("snapshot provider returned the wrong result type")
        if (type(snapshot.generation) is not int or snapshot.generation < 1
                or type(snapshot.fingerprint) is not str
                or re.fullmatch(r"[0-9a-f]{64}", snapshot.fingerprint) is None
                or type(snapshot.keyboard) is not DeviceIdentity
                or type(snapshot.keymap) is not X11KeymapSnapshot
                or type(snapshot.captured_at) not in (int, float)):
            raise X11KeymapError("snapshot provider returned malformed evidence")
        try:
            finite_time = math.isfinite(snapshot.captured_at)
        except OverflowError:
            finite_time = False
        if not finite_time:
            raise X11KeymapError("snapshot timestamp is non-finite")
        if ((snapshot.instance, snapshot.lifetime, snapshot.keyboard, snapshot.display)
                != (*self._provider._identity, self._provider._keyboard, self._provider._display)):
            raise X11KeymapError("snapshot does not match the provider's selected runtime binding")
        if previous is not None:
            if ((snapshot.instance, snapshot.lifetime, snapshot.keyboard, snapshot.display)
                    != (previous.instance, previous.lifetime, previous.keyboard, previous.display)):
                raise X11KeymapError("X11 keymap snapshot crossed its selected runtime lifetime")
            if (snapshot.generation < previous.generation
                    or (snapshot.fingerprint == previous.fingerprint
                        and snapshot.generation != previous.generation)
                    or (snapshot.fingerprint != previous.fingerprint
                        and snapshot.generation <= previous.generation)):
                raise X11KeymapError("X11 keymap generation did not advance consistently")

    def close(self) -> None:
        """Permanently retire both listener and snapshot provider."""
        if self._closed:
            return
        self._closed = True
        self._started = False
        self._current = None
        try:
            self._listener.close()
        finally:
            self._provider.close()
