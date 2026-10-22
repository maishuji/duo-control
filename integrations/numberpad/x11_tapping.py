"""Explicit X11 tapping hooks for adoption inside the sole owning driver.

This is a device-ID setting API, NOT evidence of model support. The driver must
select the numeric XInput ID, exact device name and its own coherent lifetime
identifier from trusted knowledge, serialize calls with its mutation lock, and
validate model/hotplug identity before EVERY operation. XInput IDs can be reused;
a matching name/header is only a consistency check, not a lifetime or hardware
identity proof. Retire this immutable binding when the selected lifetime ends.
There is no discovery, name-based selection, driver import, worker or autostart.
Import and construction perform no I/O.

Bind set_tapping_enabled/read_tapping_enabled as separate Mode3DriverAdapter
hooks: mode 3 requests False on activation and True on exit, not restoration of
a saved preference. The setter acknowledges only checked command completion;
the owning adapter must separately read back the requested value. Errors MAY
follow an applied mutation, including timeout/overflow/interrupts. They propagate
without retry, rollback or fallback. Readback is not CAS, a revision token, a
lease against external writers, or confirmation of physical NumberPad state.
This does NOT implement controller.Backend's managed preference contract or the
preserve-only DriverAdapter's hooks. No exclusive pointer mode is implemented.
"""


import os
import re
import selectors
import signal
import subprocess
import time
from dataclasses import dataclass, field
from typing import BinaryIO, Protocol, cast

_XINPUT = "/usr/bin/xinput"
_PROPERTY = "libinput Tapping Enabled"
_TIMEOUT = 2.0
_MAX_OUTPUT_BYTES = 65536
_CLEANUP_TIMEOUT = 1.0
_PROPERTY_LINE = re.compile(r"[ \t]+(.+?) \(([0-9]+)\):[ \t]*(.*?)[ \t]*")


class TappingError(RuntimeError):
    """Malformed/untrusted setting output or runner completion; no safe retry."""


class OutputLimitExceeded(TappingError):
    """Combined stdout/stderr exceeded the limit; mutation may have applied."""


class Runner(Protocol):
    """Trusted injectable runner; enforce bounds and propagate ALL failures.

    Return a bytes CompletedProcess for exactly argv; never retry. Pure tests
    supply fakes. The default implementation invokes only pinned xinput.
    """

    def __call__(
        self, argv: tuple[str, ...], *, timeout: float, max_output_bytes: int,
    ) -> subprocess.CompletedProcess[bytes]:
        """Complete once within the supplied time/output budgets or raise."""
        ...


def _add_note_best_effort(error: BaseException, note: str) -> None:
    """Annotate when supported, never replacing an error or interrupting cleanup."""
    try:
        add_note = getattr(error, "add_note", None)
        if callable(add_note):
            add_note(note)
    except BaseException:  # noqa: BLE001, S110 -- Annotation must not interrupt cleanup.
        # Python 3.10 has no add_note; custom lookup/callbacks may also fail.
        # Even an annotation interrupt must not skip the remaining cleanup.
        pass


def _run_xinput(
    argv: tuple[str, ...], *, timeout: float, max_output_bytes: int,
) -> subprocess.CompletedProcess[bytes]:
    """Bound both pipes and the wait by one deadline; kill the group on failure.

    Cleanup adds at most a one-second reap wait. As with ordinary subprocess
    APIs, OS process creation and uninterruptible kernel work cannot be given a
    hard real-time bound. A timeout never means a setting was not applied.
    """
    if not argv or argv[0] != _XINPUT:
        raise TappingError("Only /usr/bin/xinput may be invoked")
    env = dict(os.environ)
    env["LC_ALL"] = "C"  # Preserve DISPLAY/XAUTHORITY, make property syntax stable.
    deadline = time.monotonic() + timeout
    process = subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, shell=False, start_new_session=True,
        close_fds=True, bufsize=0, env=env,
    )
    # PIPE guarantees these handles; the casts only narrow Popen's optional types.
    stdout = cast(BinaryIO, process.stdout)
    stderr = cast(BinaryIO, process.stderr)
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    total = 0
    try:
        with selectors.DefaultSelector() as selector:
            for name, stream in (("stdout", stdout), ("stderr", stderr)):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_READ, name)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout)
                for key, _events in selector.select(remaining):
                    if time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(argv, timeout)
                    available = max_output_bytes - total
                    try:
                        # One detection byte; never drain or collect beyond the cap.
                        chunk = os.read(key.fd, min(8192, available + 1))
                    except BlockingIOError:
                        continue
                    if not chunk:
                        selector.unregister(key.fileobj)
                    elif len(chunk) > available:
                        raise OutputLimitExceeded("xinput combined output exceeds limit")
                    else:
                        buffers[key.data].extend(chunk)
                        total += len(chunk)
            process.wait(timeout=max(0.0, deadline - time.monotonic()))
    except BaseException as error:
        # Kill even if the leader exited: a descendant may still own a pipe.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            _add_note_best_effort(error, "xinput process-group cleanup failed; owner recovery required")
        stdout.close()
        stderr.close()
        try:
            process.wait(timeout=_CLEANUP_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            _add_note_best_effort(error, "xinput reap did not complete; owner recovery required")
        raise
    finally:
        stdout.close()
        stderr.close()
    return subprocess.CompletedProcess(
        argv, process.returncode, bytes(buffers["stdout"]), bytes(buffers["stderr"]),
    )


def _parse_tapping(output: bytes, device_name: str) -> bool:
    try:
        text = output.decode("utf-8", errors="strict")
    except UnicodeDecodeError as error:
        raise TappingError("xinput property inventory is not UTF-8") from error
    if any(ord(char) < 32 and char not in "\n\t" or ord(char) == 127 for char in text):
        raise TappingError("xinput property inventory contains control characters")
    lines = text.split("\n")
    if lines[0] != f"Device '{device_name}':":
        raise TappingError("xinput device header does not match the driver-selected name")
    found = None
    for line in lines[1:]:
        if not line:
            continue
        match = _PROPERTY_LINE.fullmatch(line)
        if match is None:
            raise TappingError("Malformed xinput property inventory")
        name, _atom_id, value = match.groups()
        if name == _PROPERTY:
            if found is not None:
                raise TappingError("Duplicate libinput Tapping Enabled property")
            if value not in ("0", "1"):
                raise TappingError("libinput Tapping Enabled must be exactly 0 or 1")
            found = value == "1"
    if found is None:
        raise TappingError("Missing libinput Tapping Enabled property (Default is not current)")
    return found


@dataclass(frozen=True)
class X11TappingAdapter:
    """Immutable driver-selected setting binding; construction only validates.

    device_name is the exact expected list-props header, never a selector or name
    heuristic. lifetime_id is an opaque nonempty driver-owned lifetime token, not
    discovered or authenticated here. The driver must keep all three coherent;
    this object cannot detect ID reuse or validate hotplug/model identity itself.
    Injected runners are trusted to honor the synchronous timeout/output contract.
    """

    device_id: int
    device_name: str = field(kw_only=True)
    lifetime_id: str = field(kw_only=True)
    runner: Runner = field(default=_run_xinput, kw_only=True, repr=False, compare=False)

    def __post_init__(self) -> None:
        if type(self.device_id) is not int:
            raise TypeError("device_id must be an explicit XInput integer ID, not bool/name")
        if self.device_id < 0:
            raise ValueError("device_id must be nonnegative")
        for name, value in (("device_name", self.device_name), ("lifetime_id", self.lifetime_id)):
            if type(value) is not str:
                raise TypeError(f"{name} must be an explicit string")
            if not value or value != value.strip() or not value.isprintable():
                raise ValueError(f"{name} must be nonempty printable text without edge whitespace")
        if not callable(self.runner):
            raise TypeError("runner must be callable")

    def set_tapping_enabled(self, enabled: bool) -> None:
        """Set once with checked exit; separate owner readback is still required."""
        if type(enabled) is not bool:
            raise TypeError("enabled must be bool")
        self._invoke((
            _XINPUT, "set-prop", str(self.device_id), "--type=int", "--format=8",
            _PROPERTY, "1" if enabled else "0",
        ))

    def read_tapping_enabled(self) -> bool:
        """Read the exact current property, failing closed on ambiguous inventory."""
        result = self._invoke((_XINPUT, "list-props", str(self.device_id)))
        return _parse_tapping(result.stdout, self.device_name)

    def _invoke(self, argv: tuple[str, ...]) -> subprocess.CompletedProcess[bytes]:
        result = self.runner(argv, timeout=_TIMEOUT, max_output_bytes=_MAX_OUTPUT_BYTES)
        if not isinstance(result, subprocess.CompletedProcess) or result.args != argv:
            raise TappingError("Runner must acknowledge the exact requested argv")
        if type(result.returncode) is not int:
            raise TappingError("Runner must return a completed integer exit status")
        if type(result.stdout) is not bytes or type(result.stderr) is not bytes:
            raise TappingError("Runner must return bounded stdout/stderr bytes")
        if len(result.stdout) + len(result.stderr) > _MAX_OUTPUT_BYTES:
            raise OutputLimitExceeded("xinput combined output exceeds limit")
        result.check_returncode()
        return result
